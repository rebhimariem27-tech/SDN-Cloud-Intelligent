
#!/usr/bin/env python3

from os_ken.lib.packet import packet, ethernet, arp


class ARPHandler:

    def __init__(self, controller):
        self.controller = controller
        self.logger = controller.logger

        # (requester IP, target IP) pairs sent directly to a known
        # host and not answered yet
        self.pending = set()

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

    def deliver(self, msg, host):
        """Send the packet to a learned host.

        Return False when its switch or port is unavailable.
        """

        dpid = host["dpid"]
        port_no = host["port"]

        datapath = self.controller.datapaths.get(dpid)

        if datapath is None:
            return False

        port = self.controller.switch_ports.get(
            dpid, {}
        ).get(port_no)

        ofproto = datapath.ofproto

        if port is not None and (
            port.config & ofproto.OFPPC_PORT_DOWN
            or port.state & ofproto.OFPPS_LINK_DOWN
        ):
            return False

        self.packet_out(datapath, msg.data, [port_no])

        return True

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
        eth = pkt.get_protocol(ethernet.ethernet)
        arp_pkt = pkt.get_protocol(arp.arp)

        if eth is None or arp_pkt is None:
            return

        source = (
            msg.datapath.id,
            msg.match["in_port"]
        )

        # ARP packets should originate from access ports
        if source in self.controller.link_ports:
            return

        # Gratuitous ARP: every host must receive the announcement
        if arp_pkt.src_ip == arp_pkt.dst_ip:

            self.logger.info(
                "[ARP ANNOUNCE] %s is at %s",
                arp_pkt.src_ip,
                arp_pkt.src_mac
            )

            self.flood_access_ports(msg)

        elif arp_pkt.opcode == arp.ARP_REQUEST:

            self.handle_request(msg, arp_pkt)

        elif arp_pkt.opcode == arp.ARP_REPLY:

            self.handle_reply(msg, eth, arp_pkt)

    def handle_request(self, msg, arp_pkt):

        self.logger.info(
            "[ARP REQUEST] %s asks for %s",
            arp_pkt.src_ip,
            arp_pkt.dst_ip
        )

        _, target = self.find_host_by_ip(arp_pkt.dst_ip)
        exchange = (arp_pkt.src_ip, arp_pkt.dst_ip)

        # Known destination: deliver directly. If the previous direct
        # request was not answered, the location may be outdated, so
        # broadcast instead.
        if target is not None and exchange not in self.pending:

            if self.deliver(msg, target):
                self.pending.add(exchange)
                return

        # Unknown or outdated destination: controlled broadcast
        self.flood_access_ports(msg)

    def handle_reply(self, msg, eth, arp_pkt):

        self.logger.info(
            "[ARP REPLY] %s is at %s",
            arp_pkt.src_ip,
            arp_pkt.src_mac
        )

        self.pending.discard((arp_pkt.dst_ip, arp_pkt.src_ip))

        # Use the destination MAC: the requester's IP is 0.0.0.0
        # during duplicate address detection.
        target = self.controller.hosts.get(eth.dst.lower())

        if target is None or not self.deliver(msg, target):
            self.flood_access_ports(msg)

        self.logger.info(
            "[ARP RESOLVED] %s -> %s",
            arp_pkt.src_ip,
            arp_pkt.src_mac
        )
