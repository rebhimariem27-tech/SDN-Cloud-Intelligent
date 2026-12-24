#!/usr/bin/env python3

"""
Telemetry Module

Reads the port counters of every switch each second (OpenFlow port
statistics), converts them to rates, and records them with the network
events. Files are written in data/telemetry/:

    latest/ports.csv    one line per port and per second, with the packets
                        dropped and waiting in the queue of the link
    latest/events.csv   links and switches lost or found, recoveries
    latest/run.json     settings of the controller during this run
    state.json          current state, replaced every second
"""

import csv
import json
import os
import time

from collections import deque
from datetime import datetime

from os_ken.controller import event
from os_ken.lib import hub

from controller.monitoring.queues import QueueReader
from controller.settings import read_capacity


class EventTelemetryTick(event.EventBase):
    """Sent to the controller every second to publish the state."""


def switch_name(dpid):
    """Name used by the Fat-Tree topology: 1 -> c1, 101 -> a1_1."""
    if 1 <= dpid <= 4:
        return f"c{dpid}"

    for base, layer in ((101, "a"), (201, "e")):
        if base <= dpid < base + 8:
            pod, index = divmod(dpid - base, 2)
            return f"{layer}{pod + 1}_{index + 1}"

    return f"{dpid:016x}"


class Telemetry:

    INTERVAL = 1.0

    # A rate older than this is no longer shown, in seconds
    RATE_MAX_AGE = 3.0

    # A flow is no longer shown this long after its last packet to the
    # controller: its rules last 60 seconds at most
    PATH_MAX_AGE = 75.0

    # Value sent by a switch for a counter it does not support
    UNSUPPORTED = 0xFFFFFFFFFFFFFFFF

    COUNTERS = (
        "rx_bytes", "tx_bytes", "rx_packets", "tx_packets",
        "rx_dropped", "tx_dropped", "rx_errors", "tx_errors",
    )

    PORT_FIELDS = (
        "time", "switch", "port", "peer",
        "rx_mbps", "tx_mbps", "rx_pps", "tx_pps",
        "rx_dropped", "tx_dropped", "rx_errors", "tx_errors",
        "rx_bytes", "tx_bytes", "queue_drops", "queue_waiting",
    )

    def __init__(self, controller):

        self.controller = controller
        self.logger = controller.logger

        # (DPID, port_no) -> last counters, and last computed rates
        self.previous = {}
        self.rates = {}

        # Only links with a limited capacity have a queue
        self.queues = QueueReader(self.logger) if read_capacity() else None

        self.events = deque(maxlen=20)
        self.files = []
        self.settings_saved = False
        self.enabled = False

        root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)
        )))
        self.directory = os.environ.get(
            "SDN_TELEMETRY_DIR",
            os.path.join(root, "data", "telemetry"),
        )

        try:
            self.open_files()
            self.enabled = True
        except OSError as exc:
            self.disable(exc)

    # -------------------------------------------------
    # Files
    # -------------------------------------------------

    def open_files(self):

        run = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_directory = os.path.join(self.directory, run)
        os.makedirs(run_directory, exist_ok=True)
        self.run_directory = run_directory

        self.port_writer = self.open_csv(
            os.path.join(run_directory, "ports.csv"), self.PORT_FIELDS
        )
        self.event_writer = self.open_csv(
            os.path.join(run_directory, "events.csv"),
            ("time", "type", "detail"),
        )

        latest = os.path.join(self.directory, "latest")
        if os.path.islink(latest):
            os.remove(latest)
        os.symlink(run, latest)

        self.logger.info("[TELEMETRY] Writing to %s", run_directory)

    def open_csv(self, path, header):

        file = open(path, "a", newline="", encoding="utf-8")
        self.files.append(file)
        writer = csv.writer(file)
        writer.writerow(header)
        file.flush()
        return writer

    def disable(self, exc):
        """Telemetry must never stop the network."""
        self.enabled = False
        self.logger.error("[TELEMETRY] Disabled: %s", exc)

    @staticmethod
    def now():
        return datetime.now().isoformat(timespec="milliseconds")

    # -------------------------------------------------
    # Periodic requests
    # -------------------------------------------------

    def loop(self):

        while self.enabled:

            started = time.monotonic()

            if self.queues:
                self.queues.read()

            for datapath in list(self.controller.datapaths.values()):
                try:
                    datapath.send_msg(
                        datapath.ofproto_parser.OFPPortStatsRequest(
                            datapath, 0, datapath.ofproto.OFPP_ANY
                        )
                    )
                except Exception as exc:
                    self.logger.warning(
                        "[TELEMETRY] Request to %s failed: %s",
                        switch_name(datapath.id), exc
                    )

            # The controller publishes the state from its own thread.
            self.controller.send_event(
                self.controller.name, EventTelemetryTick()
            )

            elapsed = time.monotonic() - started
            hub.sleep(max(0.1, self.INTERVAL - elapsed))

    # -------------------------------------------------
    # Port statistics
    # -------------------------------------------------

    def handle_port_stats(self, msg):

        if not self.enabled:
            return

        datapath = msg.datapath

        # Late reply from a switch that just disconnected
        if self.controller.datapaths.get(datapath.id) is not datapath:
            return

        now = self.now()
        peers = self.port_peers(datapath.id)

        try:
            for stat in msg.body:
                if stat.port_no < datapath.ofproto.OFPP_MAX:
                    self.update_port(
                        now, datapath.id, stat, peers.get(stat.port_no, "")
                    )
        except OSError as exc:
            self.disable(exc)

    def update_port(self, now, dpid, stat, peer):

        key = (dpid, stat.port_no)

        counters = {}
        for name in self.COUNTERS:
            value = getattr(stat, name)
            counters[name] = 0 if value == self.UNSUPPORTED else value

        # Age of the port according to the switch: more accurate than
        # the arrival time of the reply.
        age = stat.duration_sec + stat.duration_nsec / 1e9

        previous = self.previous.get(key)
        self.previous[key] = (age, counters)

        if previous is None:
            return

        seconds = age - previous[0]
        delta = {
            name: counters[name] - previous[1][name]
            for name in self.COUNTERS
        }

        # The port was recreated, its counters restarted from zero
        if seconds <= 0 or min(delta.values()) < 0:
            self.rates.pop(key, None)
            return

        rate = {
            "rx_mbps": round(delta["rx_bytes"] * 8 / seconds / 1e6, 3),
            "tx_mbps": round(delta["tx_bytes"] * 8 / seconds / 1e6, 3),
            "rx_pps": round(delta["rx_packets"] / seconds, 1),
            "tx_pps": round(delta["tx_packets"] / seconds, 1),
        }
        losses = [
            delta[name] for name in
            ("rx_dropped", "tx_dropped", "rx_errors", "tx_errors")
        ]

        port = switch_name(dpid), stat.port_no
        drops = self.queues.drops.get(port, 0) if self.queues else 0
        waiting = self.queues.waiting.get(port, 0) if self.queues else 0

        self.rates[key] = dict(
            rate, losses=sum(losses), queue_drops=drops,
            updated=time.monotonic()
        )

        self.port_writer.writerow([
            now, switch_name(dpid), stat.port_no, peer,
            *rate.values(), *losses,
            counters["rx_bytes"], counters["tx_bytes"], drops, waiting,
        ])

    def port_peers(self, dpid):
        """Return {port: name of the switch or host behind it}."""
        peers = {
            port: switch_name(peer)
            for port, peer, _ in
            self.controller.network_graph.links_of(dpid)
        }

        for mac, host in self.controller.hosts.items():
            if host["dpid"] == dpid:
                peers[host["port"]] = host["ip"] or mac

        return peers

    # -------------------------------------------------
    # Events and state
    # -------------------------------------------------

    def record_event(self, kind, detail):

        if not self.enabled:
            return

        now = self.now()
        self.events.append({"time": now, "type": kind, "detail": detail})

        try:
            self.event_writer.writerow([now, kind, detail])
        except OSError as exc:
            self.disable(exc)

    def forget_switch(self, dpid):

        for table in (self.previous, self.rates):
            for key in [key for key in table if key[0] == dpid]:
                del table[key]

    def settings(self):
        """How the controller was started: needed to read the figures."""
        controller = self.controller
        return {
            "capacity_mbps": controller.congestion.capacity or None,
            "ecmp": controller.packet_forwarding.ecmp,
            "rerouting": controller.congestion.rerouting,
            "prediction": controller.congestion.predicting(),
            "qos": controller.packet_forwarding.qos,
        }

    def flow_state(self, flow, switches):
        """Readable description of a flow and of its path."""
        fields = dict(flow)

        def end(side):
            mac = fields[f"eth_{side}"]
            port = fields.get(f"tcp_{side}", fields.get(f"udp_{side}"))
            name = self.controller.hosts.get(mac, {}).get("ip") or mac
            return name if port is None else f"{name}:{port}"

        return {
            "from": end("src"), "to": end("dst"),
            "path": [switch_name(dpid) for dpid in switches],
        }

    def build_paths(self):
        """Priority flows with their label, and flows that were moved."""
        forwarding = self.controller.packet_forwarding
        limit = time.monotonic() - self.PATH_MAX_AGE

        return {
            "lsp": [
                dict(self.flow_state(flow, switches), label=label)
                for flow, (label, switches, used)
                in forwarding.labels.items() if used >= limit
            ],
            "moved": [
                self.flow_state(flow, [
                    int(node.split(":")[1], 16) for node in path[1:-1]
                ])
                for flow, (path, used)
                in forwarding.overrides.items() if used >= limit
            ],
        }

    def build_links_at_risk(self):
        """Overloaded links, and links expected to be, as [from, to]."""
        congestion = self.controller.congestion
        peers = {
            (dpid, port): peer
            for dpid in self.controller.datapaths
            for port, peer, _ in
            self.controller.network_graph.links_of(dpid)
        }

        def names(links):
            return [
                [switch_name(link[0]), switch_name(peers[link])]
                for link in sorted(links) if link in peers
            ]

        return {
            "congested": names(congestion.congested),
            "expected": names(congestion.expected),
        }

    def build_state(self):

        controller = self.controller
        limit = time.monotonic() - self.RATE_MAX_AGE

        def rate(dpid, port, field):
            entry = self.rates.get((dpid, port))
            if entry is None or entry["updated"] < limit:
                return None
            return entry[field]

        links = []
        for dpid in sorted(controller.datapaths):
            for port, peer, peer_port in (
                controller.network_graph.links_of(dpid)
            ):
                # List each link once
                if dpid < peer:
                    links.append({
                        "a": switch_name(dpid), "a_port": port,
                        "b": switch_name(peer), "b_port": peer_port,
                        "a_to_b_mbps": rate(dpid, port, "tx_mbps"),
                        "b_to_a_mbps": rate(dpid, port, "rx_mbps"),
                        "a_to_b_drops": rate(dpid, port, "queue_drops"),
                        "b_to_a_drops": rate(peer, peer_port, "queue_drops"),
                    })

        hosts = [
            {
                "ip": host["ip"], "mac": mac,
                "switch": switch_name(host["dpid"]), "port": host["port"],
                "sent_mbps": rate(host["dpid"], host["port"], "rx_mbps"),
                "received_mbps": rate(host["dpid"], host["port"], "tx_mbps"),
            }
            for mac, host in controller.hosts.items()
        ]

        summary = controller.network_graph.get_summary()

        return {
            "time": self.now(),
            "run": os.path.basename(self.run_directory),
            "switches": len(controller.datapaths),
            "expected_switches": controller.EXPECTED_SWITCHES,
            "links_up": summary["inter_switch_links"],
            "expected_links": controller.EXPECTED_INTER_SWITCH_LINKS,
            "switch_names": [
                switch_name(dpid) for dpid in sorted(controller.datapaths)
            ],
            **self.settings(),
            **self.build_links_at_risk(),
            **self.build_paths(),
            "links": links,
            "hosts": hosts,
            "events": list(self.events),
        }

    def publish(self):

        if not self.enabled:
            return

        path = os.path.join(self.directory, "state.json")

        try:
            if not self.settings_saved:
                self.settings_saved = True
                settings = os.path.join(self.run_directory, "run.json")
                with open(settings, "w", encoding="utf-8") as file:
                    json.dump(self.settings(), file, indent=2)

            for file in self.files:
                file.flush()

            # Written aside then renamed, so readers never see half a file
            with open(path + ".tmp", "w", encoding="utf-8") as file:
                json.dump(self.build_state(), file, indent=2)
            os.replace(path + ".tmp", path)
        except OSError as exc:
            self.disable(exc)
