
#!/usr/bin/env python3

import networkx as nx

from os_ken.lib.packet import packet, ethernet, ipv4


class PacketForwarding:

    def __init__(self, controller):

        self.controller = controller
        self.logger = controller.logger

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
    # Calculate shortest path
    # -------------------------------------------------

    def calculate_path(self, src_mac, dst_mac):

        graph = self.controller.network_graph.graph

        source = f"host:{src_mac}"
        destination = f"host:{dst_mac}"

        if source not in graph or destination not in graph:
            return None

        try:

            paths = list(
                nx.all_shortest_paths(
                    graph,
                    source,
                    destination
                )
            )

            # Deterministic choice for the first version
            selected_path = min(paths)

            self.logger.info(
                "[PATH] %s -> %s | Candidates=%d",
                src_mac,
                dst_mac,
                len(paths)
            )

            return selected_path

        except (nx.NetworkXNoPath, nx.NodeNotFound):

            self.logger.warning("[PATH] No path available")
            return None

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
        src_mac,
        dst_mac
    ):

        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        match = parser.OFPMatch(
            in_port=in_port,
            eth_type=0x0800,
            eth_src=src_mac,
            eth_dst=dst_mac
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

        path = self.calculate_path(
            src_mac, dst_mac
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

        # Ignore packets arriving outside the selected path
        if current_hop is None:
            return

        self.logger.info(
            "[ROUTING] %s -> %s",
            ip_pkt.src,
            ip_pkt.dst
        )

        self.logger.info(
            "[SELECTED PATH] %s",
            " -> ".join(path)
        )

        # Install rules from destination to source
        for datapath, in_port, out_port in reversed(hops):

            self.install_flow(
                datapath,
                in_port,
                out_port,
                src_mac,
                dst_mac
            )

        # Forward the triggering packet
        self.send_packet(
            msg,
            current_hop[2]
        )
