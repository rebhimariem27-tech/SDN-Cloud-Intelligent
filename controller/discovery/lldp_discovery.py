
#!/usr/bin/env python3

"""
LLDP Discovery Module
Discovers switch-to-switch links using OpenFlow 1.3.
"""

import struct
import time

from os_ken.controller import event
from os_ken.lib import hub
from os_ken.lib.packet import packet, ethernet, lldp, ether_types


class EventLinkCheck(event.EventBase):
    """Sent to the controller after each LLDP cycle.

    The controller then removes silent links from its own thread, so
    that the graph is never modified by two threads at once.
    """


class LLDPDiscovery:

    LLDP_INTERVAL = 2
    LLDP_TTL = 120

    def __init__(self, controller):

        self.controller = controller
        self.logger = controller.logger

    # -------------------------------------------------
    # Build LLDP packet
    # -------------------------------------------------

    def build_lldp_packet(self, dpid, port_no, src_mac):

        pkt = packet.Packet()

        # Ethernet header
        eth = ethernet.ethernet(
            dst=lldp.LLDP_MAC_NEAREST_BRIDGE,
            src=src_mac,
            ethertype=ether_types.ETH_TYPE_LLDP
        )

        pkt.add_protocol(eth)

        # Chassis ID identifies the source switch
        chassis_id = lldp.ChassisID(
            subtype=lldp.ChassisID.SUB_LOCALLY_ASSIGNED,
            chassis_id=f"dpid:{dpid:016x}".encode("ascii")
        )

        # Port ID identifies the source port
        port_id = lldp.PortID(
            subtype=lldp.PortID.SUB_PORT_COMPONENT,
            port_id=struct.pack("!I", port_no)
        )

        ttl = lldp.TTL(ttl=self.LLDP_TTL)
        end = lldp.End()

        pkt.add_protocol(
            lldp.lldp([
                chassis_id,
                port_id,
                ttl,
                end
            ])
        )

        pkt.serialize()

        return pkt.data

    # -------------------------------------------------
    # Parse LLDP packet
    # -------------------------------------------------

    def parse_lldp_packet(self, data):

        pkt = packet.Packet(data)

        lldp_pkt = pkt.get_protocol(lldp.lldp)

        if lldp_pkt is None:
            return None

        chassis = next(
            (
                tlv for tlv in lldp_pkt.tlvs
                if isinstance(tlv, lldp.ChassisID)
            ),
            None
        )

        port = next(
            (
                tlv for tlv in lldp_pkt.tlvs
                if isinstance(tlv, lldp.PortID)
            ),
            None
        )

        if chassis is None or port is None:
            return None

        if chassis.subtype != lldp.ChassisID.SUB_LOCALLY_ASSIGNED:
            return None

        if port.subtype != lldp.PortID.SUB_PORT_COMPONENT:
            return None

        chassis_text = chassis.chassis_id.decode("ascii")

        if not chassis_text.startswith("dpid:"):
            return None

        src_dpid = int(chassis_text[5:], 16)

        if len(port.port_id) != 4:
            return None

        src_port = struct.unpack("!I", port.port_id)[0]

        return src_dpid, src_port

    # -------------------------------------------------
    # Send LLDP to one switch port
    # -------------------------------------------------

    def send_lldp(self, datapath, port):

        dpid = datapath.id
        port_no = port.port_no

        data = self.build_lldp_packet(
            dpid,
            port_no,
            port.hw_addr
        )

        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        actions = [
            parser.OFPActionOutput(port_no)
        ]

        out = parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=ofproto.OFP_NO_BUFFER,
            in_port=ofproto.OFPP_CONTROLLER,
            actions=actions,
            data=data
        )

        datapath.send_msg(out)

    # -------------------------------------------------
    # Periodic LLDP transmission
    # -------------------------------------------------

    def discovery_loop(self):

        self.logger.info("[LLDP] Discovery service started")

        while True:

            try:

                for dpid, datapath in list(
                    self.controller.datapaths.items()
                ):

                    ports = self.controller.switch_ports.get(
                        dpid, {}
                    )

                    for port in list(ports.values()):

                        ofproto = datapath.ofproto

                        # Ignore reserved OpenFlow ports
                        if port.port_no >= ofproto.OFPP_MAX:
                            continue

                        # Ignore administratively down ports
                        if port.config & ofproto.OFPPC_PORT_DOWN:
                            continue

                        # Ignore physically down ports
                        if port.state & ofproto.OFPPS_LINK_DOWN:
                            continue

                        self.send_lldp(datapath, port)

                self.controller.send_event(
                    self.controller.name, EventLinkCheck()
                )

            except Exception:

                self.logger.exception(
                    "[LLDP] Error during discovery cycle"
                )

            hub.sleep(self.LLDP_INTERVAL)

    # -------------------------------------------------
    # Process received LLDP packet
    # -------------------------------------------------

    def handle_packet(self, msg):

        result = self.parse_lldp_packet(msg.data)

        if result is None:
            return

        src_dpid, src_port = result

        dst_dpid = msg.datapath.id
        dst_port = msg.match.get("in_port")

        if dst_port is None:
            return

        # Ignore invalid or self links
        if src_dpid == dst_dpid:
            return

        if src_dpid not in self.controller.datapaths:
            return

        self.controller.register_link(
            src_dpid,
            src_port,
            dst_dpid,
            dst_port
        )
