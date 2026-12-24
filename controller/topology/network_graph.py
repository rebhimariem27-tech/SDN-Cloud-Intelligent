
#!/usr/bin/env python3

"""
Network Graph Manager

Maintains a live NetworkX representation
of the Fat-Tree topology.
"""

import networkx as nx


class NetworkGraph:

    def __init__(self):

        self.graph = nx.Graph()

        # Increased each time a path may have appeared or disappeared: a
        # decision prepared on an older version is rejected
        self.version = 0

        # Host placement: MAC -> (DPID, port)
        self.host_locations = {}

    # -------------------------------------------------
    # Switch management
    # -------------------------------------------------

    @staticmethod
    def switch_node(dpid):

        return f"switch:{dpid:016x}"

    def add_switch(self, dpid):

        node = self.switch_node(dpid)

        self.graph.add_node(
            node,
            kind="switch",
            dpid=f"{dpid:016x}"
        )

    # -------------------------------------------------
    # Inter-switch link management
    # -------------------------------------------------

    def add_inter_switch_link(
        self,
        src_dpid,
        src_port,
        dst_dpid,
        dst_port
    ):

        src_node = self.switch_node(src_dpid)
        dst_node = self.switch_node(dst_dpid)

        if src_node not in self.graph:
            self.add_switch(src_dpid)

        if dst_node not in self.graph:
            self.add_switch(dst_dpid)

        # Canonical orientation: smaller DPID first
        if src_dpid < dst_dpid:

            node1, node2 = src_node, dst_node
            port1, port2 = src_port, dst_port

        else:

            node1, node2 = dst_node, src_node
            port1, port2 = dst_port, src_port

        is_new = not self.graph.has_edge(node1, node2)

        if is_new:
            self.version += 1

        self.graph.add_edge(
            node1,
            node2,
            kind="inter-switch",
            port1=port1,
            port2=port2
        )

        return is_new

    def links_of(self, dpid):
        """Return [(port, peer DPID, peer port)] for a switch."""

        node = self.switch_node(dpid)

        if node not in self.graph:
            return []

        links = []

        for peer, edge in self.graph[node].items():

            if edge["kind"] != "inter-switch":
                continue

            # port1 belongs to the smaller DPID
            ports = (edge["port1"], edge["port2"])
            if node > peer:
                ports = ports[::-1]

            links.append((ports[0], int(peer.split(":")[1], 16), ports[1]))

        return links

    def remove_link(self, dpid, port):
        """Remove the inter-switch link attached to a port.

        Return the (DPID, port) of the other end, or None when no
        link uses this port.
        """

        for local_port, peer, peer_port in self.links_of(dpid):

            if local_port == port:
                self.graph.remove_edge(
                    self.switch_node(dpid), self.switch_node(peer)
                )
                self.version += 1
                return peer, peer_port

        return None

    def has_path(self, src_mac, dst_mac):

        source = f"host:{src_mac}"
        destination = f"host:{dst_mac}"

        return (
            source in self.graph
            and destination in self.graph
            and nx.has_path(self.graph, source, destination)
        )

    # -------------------------------------------------
    # Host management
    # -------------------------------------------------

    def add_host(self, mac, ip, dpid, port):

        host_node = f"host:{mac}"
        switch_node = self.switch_node(dpid)

        old_location = self.host_locations.get(mac)

        # Remove previous attachment if the host moved
        if old_location is not None:

            old_dpid, old_port = old_location

            if old_location != (dpid, port):

                old_switch = self.switch_node(old_dpid)

                if self.graph.has_edge(old_switch, host_node):
                    self.graph.remove_edge(old_switch, host_node)
                    self.version += 1

        if switch_node not in self.graph:
            self.add_switch(dpid)

        self.graph.add_node(
            host_node,
            kind="host",
            mac=mac,
            ip=ip
        )

        self.graph.add_edge(
            switch_node,
            host_node,
            kind="access",
            switch_port=port
        )

        self.host_locations[mac] = (dpid, port)

    # -------------------------------------------------
    # Switch removal
    # -------------------------------------------------

    def remove_switch(self, dpid):

        node = self.switch_node(dpid)

        if node in self.graph:
            self.graph.remove_node(node)
            self.version += 1

        # Remove the hosts attached to this switch
        for mac, location in list(self.host_locations.items()):

            if location[0] == dpid:
                del self.host_locations[mac]
                self.graph.remove_node(f"host:{mac}")

    # -------------------------------------------------
    # Topology statistics
    # -------------------------------------------------

    def get_summary(self):

        switches = [
            n for n, data in self.graph.nodes(data=True)
            if data.get("kind") == "switch"
        ]

        hosts = [
            n for n, data in self.graph.nodes(data=True)
            if data.get("kind") == "host"
        ]

        inter_switch_links = [
            (u, v) for u, v, data in self.graph.edges(data=True)
            if data.get("kind") == "inter-switch"
        ]

        access_links = [
            (u, v) for u, v, data in self.graph.edges(data=True)
            if data.get("kind") == "access"
        ]

        return {
            "switches": len(switches),
            "hosts": len(hosts),
            "inter_switch_links": len(inter_switch_links),
            "access_links": len(access_links),
            "total_links": self.graph.number_of_edges()
        }

    # -------------------------------------------------
    # Display topology
    # -------------------------------------------------

    def display(self):

        summary = self.get_summary()

        print("\n========== NETWORKX TOPOLOGY ==========")

        for key, value in summary.items():

            print(f"{key:22}: {value}")

        print("=======================================\n")

    # -------------------------------------------------
    # Export graph
    # -------------------------------------------------

    def export_graph(self, filepath="fat_tree.graphml"):

        nx.write_graphml(
            self.graph,
            filepath
        )

        print(f"[NETWORKX] Graph exported to {filepath}")
