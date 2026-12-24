#!/usr/bin/env python3
"""Launch Fat-Tree k=4 with two Docker web replicas behind Nginx.

Usage: python3 topology/fat_tree_cloud.py [--capacity 10]
"""

import argparse
import os
import signal
import socket
import subprocess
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
from link_capacity import limit_links
from orchestrator import CloudOrchestrator

CONTROLLER_IP = os.environ.get("CONTROLLER_IP", "127.0.0.1")
CONTROLLER_PORT = int(os.environ.get("CONTROLLER_PORT", "6633"))
MANIFEST_PATH = os.path.join(CLOUD_DIR, "manifest.yaml")
REGISTRY_PATH = os.path.join(CLOUD_DIR, "registry.json")
BALANCER = os.path.join(CLOUD_DIR, "nginx", "nginx_registry.py")
BALANCER_HOST = "h16"
BALANCER_LOG = "/tmp/sdn-nginx.log"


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


def create_network():
    """Fat-Tree with its replicas attached, not started yet."""
    net = Containernet(
        topo=FatTreeTopo(k=4),
        controller=None,
        switch=OVSSwitch,
        link=Link,
        autoSetMacs=True,
    )
    net.addController(
        "c0",
        controller=RemoteController,
        ip=CONTROLLER_IP,
        port=CONTROLLER_PORT,
    )
    orchestrator = CloudOrchestrator(MANIFEST_PATH, REGISTRY_PATH)
    orchestrator.attach(net)
    return net, orchestrator


def start_balancer(net):
    """Run Nginx in h16. It follows the registry of healthy replicas."""
    log = open(BALANCER_LOG, "w", encoding="utf-8")
    process = net.get(BALANCER_HOST).popen(
        ["python3", BALANCER], stdout=log, stderr=subprocess.STDOUT
    )
    print(f"[NGINX] Started in {BALANCER_HOST}, log: {BALANCER_LOG}")
    return process


def stop_balancer(process):
    if process is not None and process.poll() is None:
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()


def run_cloud_topology(capacity=None, delay=0, access=None):
    setLogLevel("info")
    check_controller()
    net = orchestrator = balancer = None

    try:
        info("\n*** Creating Fat-Tree k=4 and its replicas\n")
        net, orchestrator = create_network()
        print_architecture(net, orchestrator)

        info("\n*** Starting Fat-Tree network\n")
        net.start()
        if capacity:
            count = limit_links(net, capacity, delay, access)
            print(
                f"[INFO] {count} interfaces "
                f"limited to {capacity:g} Mb/s"
            )
        orchestrator.configure_replicas()
        time.sleep(3)
        debug_local_health(net, orchestrator)

        info("*** Starting health monitoring\n")
        orchestrator.start_monitoring()
        balancer = start_balancer(net)

        info("*** Containernet CLI started\n")
        CLI(net)
    finally:
        info("\n*** Stopping Fat-Tree network\n")
        stop_balancer(balancer)
        if orchestrator is not None:
            orchestrator.stop_monitoring()
        if net is not None:
            try:
                net.stop()
            except Exception as exc:
                print(f"[CLEANUP WARNING] net.stop(): {exc}")
        info("*** Network stopped\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Fat-Tree k=4 network with web replicas"
    )
    parser.add_argument(
        "--capacity", type=float,
        help="limit the links between switches, in Mb/s",
    )
    parser.add_argument(
        "--delay", type=float, default=0,
        help="delay of these links, in ms (needs --capacity)",
    )
    parser.add_argument(
        "--access", type=float,
        help="limit the links of the hosts, in Mb/s (needs --capacity)",
    )
    args = parser.parse_args()
    run_cloud_topology(args.capacity, args.delay, args.access)
