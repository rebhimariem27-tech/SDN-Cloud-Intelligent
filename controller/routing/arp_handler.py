
#!/usr/bin/env python3

from os_ken.lib.packet import packet, arp


class ARPHandler:

    def __init__(self, controller):
        self.controller = controller
        self.logger = controller.logger

    def packet_out(self, datapath, data, out_ports):

        if not out_ports:
            return

        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        actions = [
            parser.OFPActionOutput(port)
            for port in out_ports
        ]

        out = parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=ofproto.OFP_NO_BUFFER,
            in_port=ofproto.OFPP_CONTROLLER,
            actions=actions,
            data=data
        )

        datapath.send_msg(out)

    def find_host_by_ip(self, ip):

        for mac, host in self.controller.hosts.items():

            if host["ip"] == ip:
                return mac, host

        return None, None

    def flood_access_ports(self, msg):

        source_dpid = msg.datapath.id
        source_port = msg.match["in_port"]

        total_ports = 0

        for dpid, datapath in list(
            self.controller.datapaths.items()
        ):

            ports = self.controller.switch_ports.get(
                dpid, {}
            )

            out_ports = []

            for port_no, port in ports.items():

                # Ignore inter-switch links
                if (dpid, port_no) in self.controller.link_ports:
                    continue

                # Do not send back to source host
                if (dpid, port_no) == (
                    source_dpid, source_port
                ):
                    continue

                ofproto = datapath.ofproto

                # Ignore reserved or disabled ports
                if port_no >= ofproto.OFPP_MAX:
                    continue

                if port.config & ofproto.OFPPC_PORT_DOWN:
                    continue

                if port.state & ofproto.OFPPS_LINK_DOWN:
                    continue

                out_ports.append(port_no)

            self.packet_out(
                datapath,
                msg.data,
                out_ports
            )

            total_ports += len(out_ports)

        self.logger.info(
            "[ARP FLOOD] Sent to %d access ports",
            total_ports
        )

    def handle_packet(self, msg):

        pkt = packet.Packet(msg.data)
        arp_pkt = pkt.get_protocol(arp.arp)

        if arp_pkt is None:
            return

        source = (
            msg.datapath.id,
            msg.match["in_port"]
        )

        # ARP packets should originate from access ports
        if source in self.controller.link_ports:
            return

        # Search destination in the learned host table
        _, target = self.find_host_by_ip(
            arp_pkt.dst_ip
        )

        if arp_pkt.opcode == arp.ARP_REQUEST:

            self.logger.info(
                "[ARP REQUEST] %s asks for %s",
                arp_pkt.src_ip,
                arp_pkt.dst_ip
            )

            # Known destination: deliver directly
            if target is not None:

                datapath = self.controller.datapaths.get(
                    target["dpid"]
                )

                if datapath is not None:

                    self.packet_out(
                        datapath,
                        msg.data,
                        [target["port"]]
                    )

                    return

            # Unknown destination: controlled broadcast
            self.flood_access_ports(msg)

        elif arp_pkt.opcode == arp.ARP_REPLY:

            self.logger.info(
                "[ARP REPLY] %s is at %s",
                arp_pkt.src_ip,
                arp_pkt.src_mac
            )

            if target is None:
                return

            datapath = self.controller.datapaths.get(
                target["dpid"]
            )

            if datapath is None:
                return

            self.packet_out(
                datapath,
                msg.data,
                [target["port"]]
            )

            self.logger.info(
                "[ARP RESOLVED] %s -> %s",
                arp_pkt.src_ip,
                arp_pkt.src_mac
            )
