
#!/usr/bin/env python3

"""
=========================================================
       FAT-TREE TOPOLOGY - K=4
       SDN & Cloud Intelligent Project
       ENIT
=========================================================

Architecture:
    - 4 Core switches
    - 8 Aggregation switches
    - 8 Edge switches
    - 16 Hosts
    - 4 Pods
    - 48 Links

OpenFlow version: 1.3
Switch technology: Open vSwitch
"""

import argparse

from mininet.topo import Topo
from mininet.net import Mininet
from mininet.node import OVSSwitch, RemoteController
from mininet.link import Link
from mininet.cli import CLI


# =========================================================
# 1. FAT-TREE TOPOLOGY CLASS
# =========================================================

class FatTreeTopo(Topo):

    def __init__(self, k=4):

        super().__init__()

        # Validate k
        if k < 2 or k % 2 != 0:
            raise ValueError(
                "k must be an even integer greater than or equal to 2"
            )

        self.k = k
        self.half = k // 2

        # Store network elements
        # Important: do not use self.hosts or self.switches
        # because these names are already Mininet methods.

        self.core_switches = []
        self.aggregation_switches = {}
        self.edge_switches = {}
        self.host_nodes = []

        # Build topology
        self.build_core_layer()
        self.build_pods()

    # =====================================================
    # 2. SWITCH CREATION
    # =====================================================

    def add_ovs(self, name, dpid):

        switch = self.addSwitch(
            name,
            dpid=f"{dpid:016x}",
            protocols="OpenFlow13",
            failMode="secure"
        )

        return switch

    # =====================================================
    # 3. LINK CREATION
    # =====================================================

    def add_link(self, node1, node2):

        self.addLink(
            node1,
            node2)

    # =====================================================
    # 4. CORE LAYER
    # =====================================================

    def build_core_layer(self):

        print("[INFO] Creating Core Layer...")

        for group in range(self.half):

            for index in range(self.half):

                core_id = group * self.half + index + 1

                core = self.add_ovs(
                    f"c{core_id}",
                    core_id
                )

                self.core_switches.append(core)

        print(
            f"[INFO] Created {len(self.core_switches)} Core switches"
        )

    # =====================================================
    # 5. PODS
    # =====================================================

    def build_pods(self):

        print("[INFO] Creating Pods...")

        for pod in range(self.k):

            self.aggregation_switches[pod] = []
            self.edge_switches[pod] = []

            print(f"\n[INFO] Building Pod {pod + 1}")

            # ---------------------------------------------
            # 5.1 AGGREGATION LAYER
            # ---------------------------------------------

            for agg_index in range(self.half):

                agg_id = pod * self.half + agg_index + 1

                agg = self.add_ovs(
                    f"a{pod + 1}_{agg_index + 1}",
                    100 + agg_id
                )

                self.aggregation_switches[pod].append(agg)

                # Connect aggregation switch to its
                # corresponding group of Core switches.

                core_group = agg_index

                for core_index in range(self.half):

                    core_position = (
                        core_group * self.half + core_index
                    )

                    core = self.core_switches[core_position]

                    self.add_link(agg, core)

            # ---------------------------------------------
            # 5.2 EDGE LAYER
            # ---------------------------------------------

            for edge_index in range(self.half):

                edge_id = pod * self.half + edge_index + 1

                edge = self.add_ovs(
                    f"e{pod + 1}_{edge_index + 1}",
                    200 + edge_id
                )

                self.edge_switches[pod].append(edge)

                # Connect Edge to all Aggregation switches
                # in the same Pod.

                for agg in self.aggregation_switches[pod]:

                    self.add_link(edge, agg)

                # -----------------------------------------
                # 5.3 HOSTS
                # -----------------------------------------

                for host_index in range(self.half):

                    host_id = (
                        pod * self.half * self.half
                        + edge_index * self.half
                        + host_index
                        + 1
                    )

                    host = self.addHost(
                        f"h{host_id}",
                        ip=f"10.0.0.{host_id}/24"
                    )

                    self.host_nodes.append(host)

                    # Connect Host to Edge switch

                    self.add_link(host, edge)

        print("\n[INFO] All Pods created successfully!")

    # =====================================================
    # 6. TOPOLOGY STATISTICS
    # =====================================================

    def display_statistics(self):

        print("\n")
        print("=" * 50)
        print("           FAT-TREE TOPOLOGY K=4")
        print("=" * 50)

        print(
            f"Core switches        : {len(self.core_switches)}"
        )

        print(
            "Aggregation switches : "
            f"{sum(len(x) for x in self.aggregation_switches.values())}"
        )

        print(
            "Edge switches        : "
            f"{sum(len(x) for x in self.edge_switches.values())}"
        )

        print(
            f"Total switches       : {len(self.switches())}"
        )

        print(
            f"Total hosts          : {len(self.hosts())}"
        )

        print(
            f"Total links          : {len(self.links())}"
        )

        print("=" * 50)


# =========================================================
# 7. RUN MININET
# =========================================================

def run_fat_tree(capacity=None, delay=0, access=None):

    print("\n[INFO] Initializing Fat-Tree topology...")

    # Create topology
    topo = FatTreeTopo(k=4)

    # Display topology statistics
    topo.display_statistics()

    # Create Mininet network
    net = Mininet(
        topo=topo,
        controller=None,
        switch=OVSSwitch,
        link=Link,
        autoSetMacs=True,
        build=True
    )
    net.addController(
    'c0',
    controller=RemoteController,
    ip='127.0.0.1',
    port=6633
)

    try:

        print("\n[INFO] Starting Mininet network...")

        net.start()

        print("\n[INFO] Network started successfully!")

        if capacity:
            from link_capacity import limit_links

            count = limit_links(net, capacity, delay, access)
            print(
                f"[INFO] {count} interfaces "
                f"limited to {capacity:g} Mb/s"
            )

        print("\n[INFO] Checking switches...")

        for switch in net.switches:

            print(
                f"Switch: {switch.name} | "
                f"DPID: {switch.dpid}"
            )

        print("\n[INFO] Checking hosts...")

        for host in net.hosts:

            print(
                f"Host: {host.name} | "
                f"IP: {host.IP()} | "
                f"MAC: {host.MAC()}"
            )

        print("\n")
        print("=" * 50)
        print("          MININET CLI READY")
        print("=" * 50)

        print("Available commands:")
        print("  nodes       - Display all nodes")
        print("  links       - Display all links")
        print("  net         - Display network connections")
        print("  dump        - Display node information")
        print("  exit        - Stop Mininet")

        print("=" * 50)

        # Start Mininet CLI
        CLI(net)

    finally:

        print("\n[INFO] Stopping network...")

        net.stop()

        print("[INFO] Network stopped successfully!")


# =========================================================
# 8. MAIN
# =========================================================

if __name__ == "__main__":

    parser = argparse.ArgumentParser(description="Fat-Tree k=4 network")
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

    run_fat_tree(args.capacity, args.delay, args.access)

