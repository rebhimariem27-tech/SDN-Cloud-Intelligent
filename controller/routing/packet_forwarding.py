
#!/usr/bin/env python3

import os
import struct
import time
import zlib

import networkx as nx

from os_ken.lib.packet import packet, ethernet, ipv4

ETHERNET_HEADER = 14
TCP = 6
UDP = 17

# Names of the OpenFlow match fields holding the ports
PORT_FIELDS = {
    TCP: ("tcp_src", "tcp_dst"),
    UDP: ("udp_src", "udp_dst"),
}


# Fields that identify a flow, in the order used to choose its path
FLOW_FIELDS = (
    "eth_src", "eth_dst", "ip_proto",
    "tcp_src", "tcp_dst", "udp_src", "udp_dst",
)

# A moved flow is forgotten after this many seconds without a packet
# reaching the controller. Rules last 60 seconds at most.
OVERRIDE_LIFETIME = 120


class PacketForwarding:

    def __init__(self, controller):

        self.controller = controller
        self.logger = controller.logger

        # SDN_ECMP=0 sends every flow on the first path, for comparison
        self.ecmp = os.environ.get("SDN_ECMP", "1") != "0"

        # Flow -> (path, time of last use): flows moved away from a
        # congested link
        self.overrides = {}

    # -------------------------------------------------
    # Get the output port between two graph nodes
    # -------------------------------------------------

    def get_output_port(self, current, neighbor):

        graph = self.controller.network_graph.graph

        edge = graph[current][neighbor]

        # Switch -> Host
        if edge["kind"] == "access":
            return edge["switch_port"]

        # Switch -> Switch
        # NetworkGraph stores port1 on the smaller DPID
        # and port2 on the larger DPID.

        if current < neighbor:
            return edge["port1"]

        return edge["port2"]

    # -------------------------------------------------
    # Identify the flow of a packet
    # -------------------------------------------------

    @staticmethod
    def flow_fields(data, src_mac, dst_mac, protocol):
        """Return the match fields that identify the flow of a packet."""

        fields = {
            "eth_src": src_mac,
            "eth_dst": dst_mac,
            "ip_proto": protocol
        }

        if protocol not in PORT_FIELDS:
            return fields

        # Read the ports from the raw packet: os-ken does not decode
        # them in IP fragments.
        ip_header = data[ETHERNET_HEADER:]
        start = (ip_header[0] & 0x0F) * 4
        offset = struct.unpack_from("!H", ip_header, 6)[0] & 0x1FFF

        # Only the first fragment carries the ports. Open vSwitch
        # matches the following ones with ports set to zero.
        if offset or len(ip_header) < start + 4:
            ports = (0, 0)
        else:
            ports = struct.unpack_from("!HH", ip_header, start)

        fields.update(zip(PORT_FIELDS[protocol], ports))

        return fields

    # -------------------------------------------------
    # Choose one of the shortest paths (ECMP)
    # -------------------------------------------------

    def select_path(self, paths, fields):
        """Spread the flows over equal-cost paths.

        The choice only depends on the flow, so its packets all take
        the same path and stay in order. A flow moved because of a
        congestion keeps its new path while this path exists.
        """

        flow = tuple(sorted(fields.items()))

        if flow in self.overrides and self.overrides[flow][0] in paths:
            return self.overrides[flow][0]

        if not self.ecmp:
            return min(paths)

        # Always in the same order: the congestion module gives the fields
        # of a flow in another order than the packets do
        key = "|".join(
            str(fields[name]) for name in FLOW_FIELDS if name in fields
        )

        return sorted(paths)[zlib.crc32(key.encode()) % len(paths)]

    def shortest_paths(self, src_mac, dst_mac):

        try:
            return list(
                nx.all_shortest_paths(
                    self.controller.network_graph.graph,
                    f"host:{src_mac}",
                    f"host:{dst_mac}"
                )
            )

        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return []

    def calculate_path(self, src_mac, dst_mac, fields):

        paths = self.shortest_paths(src_mac, dst_mac)

        if not paths:
            self.logger.warning("[PATH] No path available")
            return None

        self.logger.info(
            "[PATH] %s -> %s | Candidates=%d",
            src_mac,
            dst_mac,
            len(paths)
        )

        return self.select_path(paths, fields)

    # -------------------------------------------------
    # Move a flow to another path
    # -------------------------------------------------

    def path_links(self, path):
        """Return the (DPID, output port) pairs between switches."""

        return [
            (int(node.split(":")[1], 16), self.get_output_port(node, peer))
            for node, peer in zip(path[1:-2], path[2:-1])
        ]

    def reroute(self, fields, path):
        """Install a flow on a chosen path. Return False if impossible."""

        hops = self.prepare_path(path)

        if not hops:
            return False

        now = time.monotonic()

        self.overrides = {
            flow: (chosen, used)
            for flow, (chosen, used) in self.overrides.items()
            if now - used < OVERRIDE_LIFETIME
        }
        self.overrides[tuple(sorted(fields.items()))] = (path, now)
        self.install_path(hops, fields)

        return True

    def install_path(self, hops, fields):

        # Install rules from destination to source
        for datapath, in_port, out_port in reversed(hops):

            self.install_flow(
                datapath,
                in_port,
                out_port,
                fields
            )

    # -------------------------------------------------
    # Prepare switch forwarding instructions
    # -------------------------------------------------

    def prepare_path(self, path):

        hops = []

        for index in range(1, len(path) - 1):

            previous = path[index - 1]
            current = path[index]
            following = path[index + 1]

            if not current.startswith("switch:"):
                return None

            dpid = int(current.split(":")[1], 16)

            datapath = self.controller.datapaths.get(dpid)

            if datapath is None:
                return None

            in_port = self.get_output_port(
                current, previous
            )

            out_port = self.get_output_port(
                current, following
            )

            hops.append(
                (datapath, in_port, out_port)
            )

        return hops

    # -------------------------------------------------
    # Install an IPv4 forwarding rule in table 1
    # -------------------------------------------------

    def install_flow(
        self,
        datapath,
        in_port,
        out_port,
        fields
    ):

        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        match = parser.OFPMatch(
            in_port=in_port,
            eth_type=0x0800,
            **fields
        )

        actions = [
            parser.OFPActionOutput(out_port)
        ]

        instructions = [
            parser.OFPInstructionActions(
                ofproto.OFPIT_APPLY_ACTIONS,
                actions
            )
        ]

        flow_mod = parser.OFPFlowMod(
            datapath=datapath,
            cookie=0x100,
            table_id=1,
            priority=100,
            idle_timeout=30,
            hard_timeout=60,
            match=match,
            instructions=instructions
        )

        datapath.send_msg(flow_mod)

        self.logger.info(
            "[FLOW INSTALLED] Switch=%016x "
            "IN=%d OUT=%d",
            datapath.id,
            in_port,
            out_port
        )

    # -------------------------------------------------
    # Forward the first packet
    # -------------------------------------------------

    def send_packet(self, msg, out_port):

        datapath = msg.datapath
        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        out = parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=ofproto.OFP_NO_BUFFER,
            in_port=msg.match["in_port"],
            actions=[
                parser.OFPActionOutput(out_port)
            ],
            data=msg.data
        )

        datapath.send_msg(out)

    # -------------------------------------------------
    # Main IPv4 packet handler
    # -------------------------------------------------

    def handle_packet(self, msg):

        pkt = packet.Packet(msg.data)

        eth = pkt.get_protocol(ethernet.ethernet)
        ip_pkt = pkt.get_protocol(ipv4.ipv4)

        if eth is None or ip_pkt is None:
            return

        src_mac = eth.src.lower()
        dst_mac = eth.dst.lower()

        # Both hosts must be known
        if src_mac not in self.controller.hosts:
            return

        if dst_mac not in self.controller.hosts:

            self.logger.warning(
                "[FORWARDING] Unknown destination %s",
                dst_mac
            )

            return

        fields = self.flow_fields(
            msg.data, src_mac, dst_mac, ip_pkt.proto
        )

        path = self.calculate_path(
            src_mac, dst_mac, fields
        )

        if path is None:
            return

        hops = self.prepare_path(path)

        if not hops:
            return

        # Identify the current switch and input port
        current_hop = next(
            (
                hop for hop in hops
                if hop[0].id == msg.datapath.id
                and hop[1] == msg.match["in_port"]
            ),
            None
        )

        self.logger.info(
            "[ROUTING] %s -> %s | Protocol=%d Ports=%s",
            ip_pkt.src,
            ip_pkt.dst,
            ip_pkt.proto,
            "/".join(
                str(fields[name])
                for name in PORT_FIELDS.get(ip_pkt.proto, ())
            ) or "-"
        )

        self.logger.info(
            "[SELECTED PATH] %s",
            " -> ".join(path)
        )

        self.install_path(hops, fields)

        # Keep the new path of a moved flow while it is active
        flow = tuple(sorted(fields.items()))

        if flow in self.overrides:
            self.overrides[flow] = (
                self.overrides[flow][0], time.monotonic()
            )

        # The packet was following an older path: hand it over directly
        # to the switch of the destination.
        if current_hop is None:
            datapath, _, out_port = hops[-1]
            self.controller.arp_handler.packet_out(
                datapath, msg.data, [out_port]
            )
            return

        # Forward the triggering packet
        self.send_packet(
            msg,
            current_hop[2]
        )
