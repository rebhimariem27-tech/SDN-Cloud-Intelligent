#!/usr/bin/env python3
"""Launch Fat-Tree k=4 with two Docker web replicas."""

import os
import socket
import sys
import time

from mininet.net import Containernet
from mininet.node import OVSSwitch, RemoteController
from mininet.link import Link
from mininet.cli import CLI
from mininet.log import info, setLogLevel

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOPOLOGY_DIR = os.path.dirname(os.path.abspath(__file__))
CLOUD_DIR = os.path.join(PROJECT_ROOT, "cloud")

for directory in (TOPOLOGY_DIR, CLOUD_DIR):
    if directory not in sys.path:
        sys.path.insert(0, directory)

from fat_tree import FatTreeTopo
from orchestrator import CloudOrchestrator

CONTROLLER_IP = os.environ.get("CONTROLLER_IP", "127.0.0.1")
CONTROLLER_PORT = int(os.environ.get("CONTROLLER_PORT", "6633"))
MANIFEST_PATH = os.path.join(CLOUD_DIR, "manifest.yaml")
REGISTRY_PATH = os.path.join(CLOUD_DIR, "registry.json")


def check_controller():
    try:
        with socket.create_connection((CONTROLLER_IP, CONTROLLER_PORT), timeout=2):
            print(f"[CONTROLLER] Reachable at {CONTROLLER_IP}:{CONTROLLER_PORT}")
    except OSError as exc:
        raise RuntimeError(
            f"OS-Ken is not reachable at {CONTROLLER_IP}:{CONTROLLER_PORT}. "
            "Start your OS-Ken application before launching this topology."
        ) from exc


def print_architecture(net, orchestrator):
    print("\n" + "=" * 52)
    print("             FAT-TREE K=4 + CLOUD")
    print("=" * 52)
    print(f"OVS switches    : {len(net.switches)}")
    print(f"Network nodes   : {len(net.hosts)}")
    print(f"Links           : {len(net.links)}")
    print(f"Docker replicas : {len(orchestrator.replicas)}")
    for replica in orchestrator.replicas:
        print(
            f"{replica['name']}: {replica['ip']} | "
            f"{replica['pod']} | {replica['switch']}"
        )
    print("=" * 52)


def debug_local_health(net, orchestrator):
    print("\n========== LOCAL WEB HEALTH DEBUG ==========")
    for replica in orchestrator.replicas:
        node = net.get(replica["name"])
        result = node.cmd(
            "python3 -c "
            + repr(
                "import urllib.request; "
                "r=urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3); "
                "print('HTTP',r.status); print(r.read().decode())"
            )
        )
        print(f"\n{replica['name']}:")
        print(result.rstrip() if result.strip() else "[ERROR] No response")
    print("============================================")


def run_cloud_topology():
    setLogLevel("info")
    check_controller()

    info("\n*** Creating Fat-Tree k=4\n")
    topo = FatTreeTopo(k=4)
    net = Containernet(
        topo=topo,
        controller=None,
        switch=OVSSwitch,
        link=Link,
        autoSetMacs=True,
    )
    orchestrator = None

    try:
        info("*** Adding remote OS-Ken controller\n")
        net.addController(
            "c0",
            controller=RemoteController,
            ip=CONTROLLER_IP,
            port=CONTROLLER_PORT,
        )

        info("*** Initializing cloud orchestrator\n")
        orchestrator = CloudOrchestrator(MANIFEST_PATH, REGISTRY_PATH)
        orchestrator.attach(net)
        print_architecture(net, orchestrator)

        info("\n*** Starting Fat-Tree network\n")
        net.start()
        orchestrator.configure_replicas()
        time.sleep(3)
        debug_local_health(net, orchestrator)

        info("*** Starting health monitoring\n")
        orchestrator.start_monitoring()

        info("*** Containernet CLI started\n")
        CLI(net)
    finally:
        info("\n*** Stopping Fat-Tree network\n")
        if orchestrator is not None:
            orchestrator.stop_monitoring()
        try:
            net.stop()
        except Exception as exc:
            print(f"[CLEANUP WARNING] net.stop(): {exc}")
        info("*** Network stopped\n")


if __name__ == "__main__":
    run_cloud_topology()

