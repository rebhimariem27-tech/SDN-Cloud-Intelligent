
#!/usr/bin/env python3

"""
Host Discovery Module

Learns hosts from ARP and IPv4 packets
received through OpenFlow Packet-In events.
"""

from os_ken.lib.packet import packet, ethernet, arp, ipv4


class HostDiscovery:

    def __init__(self, controller):

        self.controller = controller
        self.logger = controller.logger

    def handle_packet(self, msg):

        datapath = msg.datapath

        dpid = datapath.id
        in_port = msg.match.get("in_port")

        if in_port is None:
            return

        # Do not mistake an inter-switch link for a host port
        if (dpid, in_port) in self.controller.link_ports:
            return

        pkt = packet.Packet(msg.data)

        eth = pkt.get_protocol(ethernet.ethernet)

        if eth is None:
            return

        src_mac = eth.src.lower()

        # Ignore multicast and broadcast source MAC addresses
        first_octet = int(src_mac.split(":")[0], 16)

        if first_octet & 1:
            return

        src_ip = None

        # Learn source information from ARP
        arp_pkt = pkt.get_protocol(arp.arp)

        if arp_pkt is not None:

            src_ip = arp_pkt.src_ip

        # Learn source information from IPv4
        ipv4_pkt = pkt.get_protocol(ipv4.ipv4)

        if ipv4_pkt is not None:

            src_ip = ipv4_pkt.src

        # We only register an IP host when its IP is known
        if not src_ip or src_ip == "0.0.0.0":
            return

        self.controller.register_host(
            mac=src_mac,
            ip=src_ip,
            dpid=dpid,
            port=in_port
        )
