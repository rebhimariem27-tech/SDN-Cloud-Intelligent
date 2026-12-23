#!/usr/bin/env python3

"""
Congestion Module

Detects the links that stay overloaded and moves one flow at a time to
a less loaded shortest path.

Settings (environment variables of the controller):

    SDN_LINK_CAPACITY   capacity of the links between switches, in Mb/s.
                        Without it, this module does nothing.
    SDN_REROUTE         0 to detect congestion without moving flows.
"""

import os
import time

from collections import deque

from controller.monitoring.telemetry import switch_name


def read_capacity():
    try:
        return max(0.0, float(os.environ.get("SDN_LINK_CAPACITY", 0)))
    except ValueError:
        return 0.0


class CongestionControl:

    # Share of the capacity above which a link is overloaded, and below
    # which it is free again
    HIGH = 0.8
    LOW = 0.7

    # Number of consecutive seconds needed to change state, so that a
    # short burst is ignored
    CONFIRM = 3

    # Flows are measured over at least this time, in seconds
    FLOW_WINDOW = 1.8

    # After a move, wait for the new measurements, in seconds
    HOLD = 4.0

    # The same flow is not moved again before this delay, in seconds
    FLOW_HOLD = 15.0

    # Ignore the flows smaller than this share of the capacity
    MIN_FLOW = 0.05

    # The new path must be better by at least this share
    MARGIN = 0.1

    def __init__(self, controller):

        self.controller = controller
        self.logger = controller.logger

        self.capacity = read_capacity()
        self.rerouting = os.environ.get("SDN_REROUTE", "1") != "0"

        # (DPID, output port) -> consecutive seconds above or below
        self.high = {}
        self.low = {}
        self.congested = set()

        # DPID -> recent [(time, {flow: (output port, bytes)})]
        self.samples = {}
        self.partial = {}

        # Flow -> time of its last move
        self.moved = {}
        self.hold_until = 0.0

        if self.capacity:
            self.logger.info(
                "[CONGESTION] Link capacity=%g Mb/s | Rerouting=%s",
                self.capacity,
                "on" if self.rerouting else "off"
            )

    # -------------------------------------------------
    # Link load
    # -------------------------------------------------

    def load(self, link):
        """Traffic leaving a port, as a share of the link capacity."""
        rate = self.controller.telemetry.rates.get(link)
        return rate["tx_mbps"] / self.capacity if rate else 0.0

    def check(self):
        """Called every second with the latest port rates."""

        if not self.capacity:
            return

        links = {
            (dpid, port): peer
            for dpid in self.controller.datapaths
            for port, peer, _ in
            self.controller.network_graph.links_of(dpid)
        }

        # Forget the links that disappeared
        self.congested &= set(links)
        for table in (self.high, self.low):
            for link in set(table) - set(links):
                del table[link]

        for link, peer in links.items():

            load = self.load(link)
            self.high[link] = self.high.get(link, 0) + 1 if (
                load >= self.HIGH) else 0
            self.low[link] = self.low.get(link, 0) + 1 if (
                load <= self.LOW) else 0

            name = f"{switch_name(link[0])} -> {switch_name(peer)}"

            if link not in self.congested and (
                self.high[link] >= self.CONFIRM
            ):
                self.congested.add(link)
                self.logger.warning(
                    "[CONGESTION] %s at %.0f%%", name, load * 100
                )
                self.controller.telemetry.record_event(
                    "CONGESTION", f"{name} at {load * 100:.0f} %"
                )

            elif link in self.congested and (
                self.low[link] >= self.CONFIRM
            ):
                self.congested.remove(link)
                self.logger.info("[CONGESTION END] %s", name)
                self.controller.telemetry.record_event(
                    "CONGESTION_END", name
                )

        if not self.rerouting:
            return

        # Measure the flows of a switch as soon as a link looks loaded
        suspects = {link[0] for link, count in self.high.items() if count}
        for dpid in set(self.samples) - suspects:
            del self.samples[dpid]
        for dpid in suspects:
            self.request_flows(self.controller.datapaths[dpid])

        if time.monotonic() < self.hold_until:
            return

        overloaded = [
            link for link in self.congested if self.high[link]
        ]
        for link in sorted(overloaded, key=self.load, reverse=True):
            if self.relieve(link, links[link]):
                self.hold_until = time.monotonic() + self.HOLD
                return

    # -------------------------------------------------
    # Flow measurements
    # -------------------------------------------------

    def request_flows(self, datapath):

        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        self.partial.pop(datapath.id, None)
        datapath.send_msg(parser.OFPFlowStatsRequest(
            datapath, 0, 1,
            ofproto.OFPP_ANY, ofproto.OFPG_ANY,
            self.controller.PATH_COOKIE, 0xFFFFFFFFFFFFFFFF,
            parser.OFPMatch()
        ))

    def handle_flow_stats(self, msg):

        dpid = msg.datapath.id
        flows = self.partial.setdefault(dpid, {})

        for stat in msg.body:
            fields = dict(stat.match.items())
            fields.pop("in_port", None)
            fields.pop("eth_type", None)

            for instruction in stat.instructions:
                for action in getattr(instruction, "actions", ()):
                    port = getattr(action, "port", None)
                    if port is not None:
                        flows[tuple(sorted(fields.items()))] = (
                            port, stat.byte_count
                        )

        # A long reply comes in several messages
        if msg.flags & msg.datapath.ofproto.OFPMPF_REPLY_MORE:
            return

        self.samples.setdefault(dpid, deque(maxlen=5)).append(
            (time.monotonic(), self.partial.pop(dpid))
        )

    def flow_rates(self, link):
        """[(rate in Mb/s, flow)] sent to a link, the largest first.

        These are measured before the queue of the port: they include
        the packets that the link then drops.
        """
        dpid, port = link
        samples = self.samples.get(dpid)

        if not samples:
            return []

        now, latest = samples[-1]
        older = [s for s in samples if now - s[0] >= self.FLOW_WINDOW]

        if not older:
            return []

        before, previous = older[-1]
        rates = []

        for flow, (output, count) in latest.items():
            if output != port or previous.get(flow, (None,))[0] != port:
                continue
            delta = count - previous[flow][1]
            if delta > 0:
                rates.append((delta * 8 / (now - before) / 1e6, flow))

        return sorted(rates, reverse=True)

    # -------------------------------------------------
    # Rerouting
    # -------------------------------------------------

    def relieve(self, link, peer):
        """Move one flow away from an overloaded link."""

        now = time.monotonic()
        self.moved = {
            flow: moment for flow, moment in self.moved.items()
            if now - moment < self.FLOW_HOLD
        }

        rates = self.flow_rates(link)
        offered = max(
            self.load(link),
            sum(rate for rate, _ in rates) / self.capacity
        )
        forwarding = self.controller.packet_forwarding

        for rate, flow in rates:

            demand = rate / self.capacity

            if demand < self.MIN_FLOW:
                break

            if flow in self.moved:
                continue

            fields = dict(flow)
            paths = forwarding.shortest_paths(
                fields["eth_src"], fields["eth_dst"]
            )
            if len(paths) < 2:
                continue

            current = forwarding.path_links(
                forwarding.select_path(paths, fields)
            )
            if link not in current:
                continue

            # Load of the busiest link of each path after the move
            choices = []
            for path in paths:
                path_links = forwarding.path_links(path)
                if link not in path_links:
                    choices.append((max(
                        self.load(other) + demand
                        for other in path_links if other not in current
                    ), path))

            if not choices:
                continue

            expected, path = min(choices)

            if expected > offered - self.MARGIN:
                continue

            if not forwarding.reroute(fields, path):
                continue

            self.moved[flow] = now
            self.report(fields, rate, link, peer, path)
            return True

        return False

    def report(self, fields, rate, link, peer, path):

        def address(side):
            mac = fields[f"eth_{side}"]
            host = self.controller.hosts.get(mac, {})
            port = fields.get(f"tcp_{side}", fields.get(f"udp_{side}"))
            name = host.get("ip") or mac
            return name if port is None else f"{name}:{port}"

        # The switch in the middle is enough to identify the path
        route = [
            switch_name(int(node.split(":")[1], 16)) for node in path[1:-1]
        ]
        detail = (
            f"{address('src')} -> {address('dst')} "
            f"via {route[len(route) // 2]} ({rate:.1f} Mb/s)"
        )
        self.logger.info(
            "[REROUTE] %s | Leaving %s -> %s | Path=%s",
            detail, switch_name(link[0]), switch_name(peer),
            " > ".join(route)
        )
        self.controller.telemetry.record_event("REROUTE", detail)
