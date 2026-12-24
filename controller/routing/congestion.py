#!/usr/bin/env python3

"""
Congestion Module

Detects the links that stay overloaded, or that are about to be, and
moves one flow at a time to a less loaded shortest path.

Settings (environment variables of the controller):

    SDN_LINK_CAPACITY   capacity of the links between switches, in Mb/s.
                        Without it, this module does nothing.
    SDN_REROUTE         0 to detect congestion without moving flows.
"""

import os
import time

from collections import deque

from controller.monitoring.telemetry import switch_name
from controller.routing.prediction import LoadPredictor
from controller.settings import read_capacity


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

    # Number of consecutive warnings needed to act
    CONFIRM_FORECAST = 2

    # Flows are measured on the switches with a link above this share
    WATCH = 0.3

    def __init__(self, controller):

        self.controller = controller
        self.logger = controller.logger

        self.capacity = read_capacity()
        self.rerouting = os.environ.get("SDN_REROUTE", "1") != "0"

        # (DPID, output port) -> consecutive seconds above or below
        self.high = {}
        self.low = {}
        self.congested = set()

        # Links expected to be overloaded soon
        self.predictor = LoadPredictor(self.logger) if (
            self.capacity) else None
        self.rising = {}
        self.expected = set()
        self.known_links = set()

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

    def predicting(self):
        return self.predictor is not None and self.predictor.enabled

    def level(self, link):
        """Current load, or at least HIGH if an overload is expected."""
        load = self.load(link)
        return max(load, self.HIGH) if self.predictor.warns(link) else load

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
        self.expected &= set(links)
        for table in (self.high, self.low, self.rising):
            for link in set(table) - set(links):
                del table[link]

        # A failure moves many flows at once: restart the forecasts
        if set(links) != self.known_links:
            self.predictor.forget(list(self.predictor.history))
            self.known_links = set(links)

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

            self.predict(link, load, name)

        if not self.rerouting:
            return

        # Measure the flows before they are needed: a rate takes two
        # measurements
        suspects = {
            link[0] for link in links if self.load(link) >= self.WATCH
        }
        for dpid in set(self.samples) - suspects:
            del self.samples[dpid]
        for dpid in suspects:
            self.request_flows(self.controller.datapaths[dpid])

        if time.monotonic() < self.hold_until:
            return

        overloaded = [
            link for link in self.congested if self.high[link]
        ] + [
            link for link in self.expected - self.congested
            if self.rising[link]
        ]
        for link in sorted(overloaded, key=self.level, reverse=True):
            if self.relieve(link, links[link]):
                self.hold_until = time.monotonic() + self.HOLD
                return

    def predict(self, link, load, name):
        """Update the forecast of a link and report a coming overload."""

        self.predictor.observe(link, load)
        count = self.rising.get(link, 0)

        # A link that is suddenly full was not predicted: it is left to
        # the detection, which ignores the short bursts
        if self.predictor.warns(link) and (load < self.HIGH or count):
            self.rising[link] = count + 1
        else:
            self.rising[link] = 0

        if link in self.expected:
            if link in self.congested or not self.rising[link]:
                self.expected.remove(link)

        elif link not in self.congested and (
            self.rising[link] >= self.CONFIRM_FORECAST
        ):
            self.expected.add(link)
            detail = (
                f"{name} at {load * 100:.0f} %, overload expected within "
                f"{self.predictor.horizon} s "
                f"(risk {self.predictor.risk(link) * 100:.0f} %)"
            )
            self.logger.warning("[PREDICTION] %s", detail)
            self.controller.telemetry.record_event("PREDICTION", detail)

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
            flow = tuple(sorted(fields.items()))

            # After the first switch, a priority flow is only known by
            # its label
            if "mpls_label" in fields:
                flow = self.controller.packet_forwarding.flow_of_label(
                    fields["mpls_label"]
                )
                if flow is None:
                    continue

            for instruction in stat.instructions:
                for action in getattr(instruction, "actions", ()):
                    port = getattr(action, "port", None)
                    if port is not None:
                        flows[flow] = (port, stat.byte_count)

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

    def demand(self, link):
        """Load of a link, with the traffic that it cannot carry."""
        return max(
            self.level(link),
            sum(rate for rate, _ in self.flow_rates(link)) / self.capacity
        )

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
        offered = self.demand(link)
        # If the link is expected to fill up, its flows will grow too
        load = self.load(link)
        growth = min(2.0, self.level(link) / load) if load else 1.0
        forwarding = self.controller.packet_forwarding

        for rate, flow in rates:

            demand = rate / self.capacity

            if demand < self.MIN_FLOW:
                break

            if flow in self.moved:
                continue

            fields = dict(flow)

            # Priority flows have their own queue: move the others
            if "ip_dscp" in fields:
                continue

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

            # Busiest link of each path after the move, now or in the
            # next seconds. The links shared with the current path keep
            # the same traffic.
            choices = []
            for path in paths:
                path_links = forwarding.path_links(path)
                if link not in path_links:
                    choices.append((max(
                        self.demand(other) if other in current
                        else self.level(other) + demand * growth
                        for other in path_links
                    ), path))

            if not choices:
                continue

            expected, path = min(choices)

            if expected > offered - self.MARGIN:
                continue

            if not forwarding.reroute(fields, path):
                continue

            changed = set(current) | set(forwarding.path_links(path))
            self.predictor.forget(changed)
            self.expected -= changed
            for other in changed:
                self.rising[other] = 0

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
