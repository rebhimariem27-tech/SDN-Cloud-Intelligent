
#!/usr/bin/env python3

import os
import struct
import time
import zlib

import networkx as nx

from os_ken.lib.packet import packet, ethernet, ipv4

from controller.monitoring.telemetry import switch_name
from controller.settings import read_capacity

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

# Priority traffic: IP packets marked DSCP 46 (Expedited Forwarding, the
# usual mark of voice). It follows an MPLS path, with this class in the
# labels. The queues are set in topology/link_capacity.py.
PRIORITY_DSCP = 46
PRIORITY_TC = 5
ETH_TYPE_IP = 0x0800
ETH_TYPE_MPLS = 0x8847
FIRST_LABEL = 16
LAST_LABEL = 0xFFFFF

# A label is forgotten after this many seconds without a packet reaching
# the controller. Rules last 60 seconds on the first switch, and 90
# seconds without traffic on the next ones: a label is never reused while
# a switch knows it.
LABEL_LIFETIME = 180

# After installing a flow, its packets already on their way to the controller
# are handed over without computing its path again, for this many seconds
REPEAT_TIME = 1.0

# A moved flow is forgotten after this many seconds without a packet
# reaching the controller. Rules last 60 seconds at most.
OVERRIDE_LIFETIME = 120


class PacketForwarding:

    def __init__(self, controller):

        self.controller = controller
        self.logger = controller.logger

        # SDN_ECMP=0 sends every flow on the first path, for comparison
        self.ecmp = os.environ.get("SDN_ECMP", "1") != "0"

        # The queues only exist on links with a limited capacity
        self.qos = bool(read_capacity()) and (
            os.environ.get("SDN_QOS", "1") != "0"
        )

        # Flow -> [label, switches of its path, time of last use]
        self.labels = {}
        self.next_label = FIRST_LABEL

        # Flow -> (path, time of last use): flows moved away from a
        # congested link
        self.overrides = {}

        # Packet key -> (time, graph version, last switch, output port)
        self.recent = {}

        # Shortest paths already computed for this version of the graph
        self.paths = {}
        self.paths_version = None

    # -------------------------------------------------
    # Packets of a flow that was just installed
    # -------------------------------------------------

    @staticmethod
    def packet_key(msg):
        """Identify the flow of an IPv4 packet without decoding it all.

        Return None for the other packets, and for the rare IPv4 packets
        with options or fragments.
        """
        data = msg.data

        if len(data) < 38 or data[12:15] != b"\x08\x00\x45" or (
            data[20] & 0x3F or data[21]
        ):
            return None

        # Switch, port, MAC addresses, DSCP, protocol, TCP/UDP ports
        return (
            msg.datapath.id, msg.match["in_port"], data[:12],
            data[15] >> 2, data[23],
            data[34:38] if data[23] in PORT_FIELDS else b""
        )

    def forward_again(self, msg):
        """Hand over a packet of a flow installed a moment ago.

        When a flow starts, all its packets reach the controller until the
        rules are active. Computing the path for each of them would keep the
        controller too busy to read LLDP, and healthy links would seem down.
        """
        entry = self.recent.get(self.packet_key(msg))

        if entry is None:
            return False

        moment, version, datapath, out_port = entry

        if (
            time.monotonic() - moment > REPEAT_TIME
            or version != self.controller.network_graph.version
        ):
            return False

        self.controller.arp_handler.packet_out(
            datapath, msg.data, [out_port]
        )
        return True

    def remember(self, msg, hops):

        now = time.monotonic()

        if len(self.recent) > 5000:
            self.recent = {
                key: entry for key, entry in self.recent.items()
                if now - entry[0] <= REPEAT_TIME
            }

        key = self.packet_key(msg)

        if key is None:
            return

        datapath, _, out_port = hops[-1]
        entry = (
            now, self.controller.network_graph.version, datapath, out_port
        )
        self.recent[key] = entry

        # A packet may reach the next switches before their rules
        for datapath, in_port, _ in hops:
            self.recent[(datapath.id, in_port) + key[2:]] = entry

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

    def flow_fields(self, data, src_mac, dst_mac, protocol):
        """Return the match fields that identify the flow of a packet."""

        fields = {
            "eth_src": src_mac,
            "eth_dst": dst_mac,
            "ip_proto": protocol
        }

        if self.qos and data[ETHERNET_HEADER + 1] >> 2 == PRIORITY_DSCP:
            fields["ip_dscp"] = PRIORITY_DSCP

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

        version = self.controller.network_graph.version

        if version != self.paths_version:
            self.paths.clear()
            self.paths_version = version

        pair = (src_mac, dst_mac)

        if pair not in self.paths:
            found = self.compute_paths(src_mac, dst_mac)
            # A host may be missing only because it is not discovered yet
            if not found:
                return []
            self.paths[pair] = found

        return self.paths[pair]

    def compute_paths(self, src_mac, dst_mac):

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

    def reroute(self, fields, path, version):
        """Install a flow on a chosen path. Return False if impossible.

        version is the graph version on which the path was chosen.
        """

        current = self.controller.network_graph.version

        if version != current:
            self.logger.info(
                "[REROUTE REJECTED] Chosen on graph version %d, now %d",
                version, current
            )
            return False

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

        # Hosts of the same switch do not need a label
        if "ip_dscp" in fields and len(hops) > 1:
            self.install_label_path(hops, fields)
            return

        # Install rules from destination to source
        for datapath, in_port, out_port in reversed(hops):

            self.install_flow(
                datapath,
                in_port,
                out_port,
                fields
            )

    # -------------------------------------------------
    # MPLS paths of the priority flows
    # -------------------------------------------------

    def get_label(self, fields, hops):
        """Return the label of a flow, a new one the first time."""

        now = time.monotonic()
        self.labels = {
            flow: entry for flow, entry in self.labels.items()
            if now - entry[2] < LABEL_LIFETIME
        }

        flow = tuple(sorted(fields.items()))
        switches = [datapath.id for datapath, _, _ in hops]
        entry = self.labels.get(flow)

        if entry is None:
            used = {label for label, _, _ in self.labels.values()}
            while self.next_label in used:
                self.advance_label()
            entry = self.labels[flow] = [self.next_label, None, now]
            self.advance_label()

        if entry[1] != switches:
            self.report_label(fields, entry[0], switches)

        entry[1:] = switches, now

        return entry[0]

    def advance_label(self):
        self.next_label = (
            FIRST_LABEL if self.next_label >= LAST_LABEL
            else self.next_label + 1
        )

    def report_label(self, fields, label, switches):

        def address(mac):
            return self.controller.hosts.get(mac, {}).get("ip") or mac

        names = [switch_name(dpid) for dpid in switches]
        detail = (
            f"{address(fields['eth_src'])} -> {address(fields['eth_dst'])} "
            f"label {label} via {names[len(names) // 2]}"
        )
        self.logger.info("[LSP] %s | Path=%s", detail, " > ".join(names))
        self.controller.telemetry.record_event("LSP", detail)

    def flow_of_label(self, label):
        """Return the flow that uses a label, or None."""
        return next(
            (
                flow for flow, entry in self.labels.items()
                if entry[0] == label
            ),
            None
        )

    def install_label_path(self, hops, fields):
        """Push a label on the first switch, remove it on the last one."""

        label = self.get_label(fields, hops)
        last = len(hops) - 1

        for index in range(last, -1, -1):

            datapath, in_port, out_port = hops[index]
            parser = datapath.ofproto_parser
            output = parser.OFPActionOutput(out_port)

            if index == 0:
                match = {"eth_type": ETH_TYPE_IP, **fields}
                actions = [
                    parser.OFPActionPushMpls(ETH_TYPE_MPLS),
                    parser.OFPActionSetField(mpls_label=label),
                    parser.OFPActionSetField(mpls_tc=PRIORITY_TC),
                    output
                ]
            else:
                match = {"eth_type": ETH_TYPE_MPLS, "mpls_label": label}
                actions = [output]
                if index == last:
                    actions.insert(0, parser.OFPActionPopMpls(ETH_TYPE_IP))

            # The next switches keep their rules longer than the first
            # one, so that a labelled packet always finds one
            self.add_rule(
                datapath, {"in_port": in_port, **match}, actions,
                priority=110,
                idle_timeout=90 if index else 30,
                hard_timeout=0 if index else 60
            )

    def handle_labelled_packet(self, msg):
        """A labelled packet found no rule: deliver it without label."""

        # Ethernet addresses, IPv4 type, then the packet after the label
        data = msg.data[:12] + struct.pack("!H", ETH_TYPE_IP) + msg.data[18:]
        self.handle_packet(msg, data, labelled=True)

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

        self.add_rule(
            datapath,
            {"in_port": in_port, "eth_type": ETH_TYPE_IP, **fields},
            [parser.OFPActionOutput(out_port)],
            priority=110 if "ip_dscp" in fields else 100
        )

        self.logger.debug(
            "[FLOW INSTALLED] Switch=%016x "
            "IN=%d OUT=%d",
            datapath.id,
            in_port,
            out_port
        )

    @staticmethod
    def add_rule(
        datapath, match, actions, priority,
        idle_timeout=30, hard_timeout=60
    ):

        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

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
            priority=priority,
            idle_timeout=idle_timeout,
            hard_timeout=hard_timeout,
            match=parser.OFPMatch(**match),
            instructions=instructions
        )

        datapath.send_msg(flow_mod)

    # -------------------------------------------------
    # Main IPv4 packet handler
    # -------------------------------------------------

    def handle_packet(self, msg, data=None, labelled=False):

        data = msg.data if data is None else data
        pkt = packet.Packet(data)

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
            data, src_mac, dst_mac, ip_pkt.proto
        )

        path = self.calculate_path(
            src_mac, dst_mac, fields
        )

        if path is None:
            return

        hops = self.prepare_path(path)

        if not hops:
            return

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
        self.remember(msg, hops)

        # Keep the new path of a moved flow while it is active
        flow = tuple(sorted(fields.items()))

        if flow in self.overrides:
            self.overrides[flow] = (
                self.overrides[flow][0], time.monotonic()
            )

        # Hand the packet over to the switch of the destination: on the way,
        # it could reach a switch before its rule, or without its label.
        datapath, _, out_port = hops[-1]
        self.controller.arp_handler.packet_out(
            datapath, data, [out_port]
        )
