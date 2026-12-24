#!/usr/bin/env python3

"""
Queue Module

Reads the packets dropped by the queues of the links. OpenFlow port counters
do not show them: the switch has already sent these packets when the queue of
the link (Linux tc, see topology/link_capacity.py) drops them. The controller
runs on the same machine as the emulated switches, so it can ask tc.
"""

import json
import re
import subprocess

# e4_2-eth3 is port 3 of e4_2
INTERFACE = re.compile(r"([ace]\d(?:_\d)?)-eth(\d+)")


class QueueReader:

    def __init__(self, logger):

        self.logger = logger
        self.enabled = True

        # (switch, port) -> packets dropped since the last reading, and
        # packets waiting now
        self.drops = {}
        self.waiting = {}
        self.totals = {}

    def read(self):
        """Called every second."""

        if not self.enabled:
            return

        try:
            output = subprocess.run(
                ["tc", "-s", "-j", "qdisc", "show"],
                capture_output=True, timeout=2, check=True
            ).stdout
            queues = json.loads(output)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            # Measurements must never stop the network
            self.enabled = False
            self.drops.clear()
            self.waiting.clear()
            self.logger.warning("[QUEUES] Not measured: %s", exc)
            return

        self.update(queues)

    def update(self, queues):

        totals, waiting = {}, {}

        for queue in queues:
            found = INTERFACE.fullmatch(queue.get("dev", ""))
            # The first queue of an interface counts for the inner ones
            if not found or not queue.get("root") or queue["kind"] != "tbf":
                continue
            key = found.group(1), int(found.group(2))
            totals[key] = queue.get("drops", 0)
            waiting[key] = queue.get("qlen", 0)

        self.drops = {
            key: max(0, total - self.totals.get(key, total))
            for key, total in totals.items()
        }
        self.waiting = waiting
        self.totals = totals
