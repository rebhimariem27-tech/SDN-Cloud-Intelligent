#!/usr/bin/env python3
"""Fat-Tree SDN controller for os-ken / OpenFlow 1.3."""

import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from os_ken.base import app_manager
from os_ken.controller import ofp_event
from os_ken.controller.handler import (
    CONFIG_DISPATCHER,
    MAIN_DISPATCHER,
    DEAD_DISPATCHER,
    set_ev_cls,
)
from os_ken.ofproto import ofproto_v1_3
from os_ken.lib import hub
from os_ken.lib.packet import packet, ethernet, ether_types

from controller.discovery.lldp_discovery import LLDPDiscovery
from controller.discovery.host_discovery import HostDiscovery
from controller.topology.network_graph import NetworkGraph
from controller.routing.arp_handler import ARPHandler
from controller.routing.packet_forwarding import PacketForwarding


class FatTreeController(app_manager.OSKenApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    EXPECTED_SWITCHES = 20
    EXPECTED_INTER_SWITCH_LINKS = 32
    EXPECTED_PORTS_PER_SWITCH = 4

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # DPID -> OpenFlow datapath
        self.datapaths = {}

        # DPID -> {port_no: port_description}
        self.switch_ports = {}

        # Set of (DPID, port_no) known to be inter-switch ports
        self.link_ports = set()

        # MAC -> {ip, dpid, port}
        self.hosts = {}

        self.network_graph = NetworkGraph()

        self.lldp_discovery = LLDPDiscovery(self)
        self.host_discovery = HostDiscovery(self)
        self.arp_handler = ARPHandler(self)
        self.packet_forwarding = PacketForwarding(self)

        self.discovery_thread = hub.spawn(
            self.lldp_discovery.discovery_loop
        )

        self.logger.info("========================================")
        self.logger.info(" FAT-TREE SDN CONTROLLER")
        self.logger.info(" OpenFlow version: 1.3")
        self.logger.info(" LLDP discovery: enabled")
        self.logger.info(" Host discovery: enabled")
        self.logger.info(" NetworkX graph: initialized")
        self.logger.info("========================================")

    # -----------------------------------------------------
    # OpenFlow flow installation
    # -----------------------------------------------------
    def add_flow(
        self,
        datapath,
        table_id,
        priority,
        match,
        instructions,
        idle_timeout=0,
        hard_timeout=0,
        cookie=0,
    ):
        parser = datapath.ofproto_parser
        flow_mod = parser.OFPFlowMod(
            datapath=datapath,
            cookie=cookie,
            table_id=table_id,
            priority=priority,
            match=match,
            instructions=instructions,
            idle_timeout=idle_timeout,
            hard_timeout=hard_timeout,
        )
        datapath.send_msg(flow_mod)

    # -----------------------------------------------------
    # Switch feature negotiation and two-table pipeline
    # -----------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        datapath = ev.msg.datapath
        dpid = datapath.id
        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        self.datapaths[dpid] = datapath
        self.switch_ports.setdefault(dpid, {})
        self.network_graph.add_switch(dpid)

        self.logger.info("[SWITCH CONNECTED] DPID=%016x", dpid)

        controller_actions = [
            parser.OFPActionOutput(
                ofproto.OFPP_CONTROLLER,
                ofproto.OFPCML_NO_BUFFER,
            )
        ]
        controller_instructions = [
            parser.OFPInstructionActions(
                ofproto.OFPIT_APPLY_ACTIONS,
                controller_actions,
            )
        ]

        # Table 0: LLDP to controller.
        self.add_flow(
            datapath,
            table_id=0,
            priority=400,
            match=parser.OFPMatch(
                eth_type=ether_types.ETH_TYPE_LLDP
            ),
            instructions=controller_instructions,
        )

        # Table 0: ARP to controller.
        self.add_flow(
            datapath,
            table_id=0,
            priority=300,
            match=parser.OFPMatch(eth_type=0x0806),
            instructions=controller_instructions,
        )

        # Table 0 table-miss: continue to table 1.
        self.add_flow(
            datapath,
            table_id=0,
            priority=0,
            match=parser.OFPMatch(),
            instructions=[parser.OFPInstructionGotoTable(1)],
        )

        # Table 1 table-miss: send unknown packets to controller.
        self.add_flow(
            datapath,
            table_id=1,
            priority=0,
            match=parser.OFPMatch(),
            instructions=controller_instructions,
        )

        self.logger.info(
            "[PIPELINE] Tables 0 and 1 initialized on %016x",
            dpid,
        )

        # Ask OVS for its physical port descriptions.
        request = parser.OFPPortDescStatsRequest(datapath, 0)
        datapath.send_msg(request)

    # -----------------------------------------------------
    # Initial topology readiness gate
    # -----------------------------------------------------
    def topology_ready(self):
        summary = self.network_graph.get_summary()

        return (
            len(self.datapaths) == self.EXPECTED_SWITCHES
            and summary["switches"] == self.EXPECTED_SWITCHES
            and summary["inter_switch_links"]
            == self.EXPECTED_INTER_SWITCH_LINKS
            and all(
                len(self.switch_ports.get(dpid, {}))
                == self.EXPECTED_PORTS_PER_SWITCH
                for dpid in self.datapaths
            )
        )

    # -----------------------------------------------------
    # Port discovery
    # -----------------------------------------------------
    @set_ev_cls(
        ofp_event.EventOFPPortDescStatsReply,
        MAIN_DISPATCHER,
    )
    def port_desc_stats_reply_handler(self, ev):
        datapath = ev.msg.datapath
        dpid = datapath.id
        ports = {}

        for port in ev.msg.body:
            if port.port_no >= datapath.ofproto.OFPP_MAX:
                continue
            ports[port.port_no] = port

        self.switch_ports[dpid] = ports

        self.logger.info(
            "[PORT DISCOVERY] Switch=%016x Ports=%d",
            dpid,
            len(ports),
        )

    # -----------------------------------------------------
    # Port state changes
    # -----------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPPortStatus, MAIN_DISPATCHER)
    def port_status_handler(self, ev):
        dpid = ev.msg.datapath.id
        port = ev.msg.desc
        ports = self.switch_ports.get(dpid, {})

        # Only refresh known ports: topology_ready() relies on
        # the number of ports per switch.
        if port.port_no in ports:
            ports[port.port_no] = port

    # -----------------------------------------------------
    # Switch state changes
    # -----------------------------------------------------
    @set_ev_cls(
        ofp_event.EventOFPStateChange,
        [MAIN_DISPATCHER, DEAD_DISPATCHER],
    )
    def switch_state_handler(self, ev):
        datapath = ev.datapath
        if datapath is None or datapath.id is None:
            self.logger.warning(
                "[SWITCH STATE] Event received without a valid datapath"
            )
            return

        dpid = datapath.id

        if ev.state == MAIN_DISPATCHER:
            self.datapaths[dpid] = datapath
            return

        if ev.state == DEAD_DISPATCHER:
            self.logger.warning(
                "[SWITCH DISCONNECTED] DPID=%016x",
                dpid,
            )
            self.datapaths.pop(dpid, None)
            self.switch_ports.pop(dpid, None)
            self.link_ports = {
                item for item in self.link_ports if item[0] != dpid
            }
            self.network_graph.remove_switch(dpid)

            for mac, host in list(self.hosts.items()):
                if host["dpid"] == dpid:
                    del self.hosts[mac]

    # -----------------------------------------------------
    # LLDP link registration
    # -----------------------------------------------------
    def register_link(
        self,
        src_dpid,
        src_port,
        dst_dpid,
        dst_port,
    ):
        self.link_ports.add((src_dpid, src_port))
        self.link_ports.add((dst_dpid, dst_port))

        is_new = self.network_graph.add_inter_switch_link(
            src_dpid,
            src_port,
            dst_dpid,
            dst_port,
        )

        if is_new:
            self.logger.info(
                "[LLDP LINK DISCOVERED] %016x:%d <--> %016x:%d",
                src_dpid,
                src_port,
                dst_dpid,
                dst_port,
            )
            self.display_topology_summary()

    # -----------------------------------------------------
    # Host registration
    # -----------------------------------------------------
    def delete_host_flows(self, mac):
        """Remove the forwarding rules from and to a host."""
        for datapath in list(self.datapaths.values()):
            parser = datapath.ofproto_parser
            ofproto = datapath.ofproto

            for field in ("eth_src", "eth_dst"):
                datapath.send_msg(parser.OFPFlowMod(
                    datapath=datapath,
                    cookie=0x100,
                    cookie_mask=0xFFFFFFFFFFFFFFFF,
                    table_id=1,
                    command=ofproto.OFPFC_DELETE,
                    out_port=ofproto.OFPP_ANY,
                    out_group=ofproto.OFPG_ANY,
                    match=parser.OFPMatch(**{field: mac}),
                ))

    def register_host(self, mac, ip, dpid, port):
        mac = mac.lower()
        previous = self.hosts.get(mac)

        is_new = (
            previous is None
            or previous["dpid"] != dpid
            or previous["port"] != port
            or previous["ip"] != ip
        )

        # An IP belongs to the last host that used it.
        for other_mac, other in self.hosts.items():
            if other_mac != mac and other["ip"] == ip:
                self.logger.warning(
                    "[HOST IP CHANGED] %s moved from %s to %s",
                    ip,
                    other_mac,
                    mac,
                )
                other["ip"] = ""

        if previous is not None and (
            (previous["dpid"], previous["port"]) != (dpid, port)
        ):
            self.delete_host_flows(mac)

        self.hosts[mac] = {
            "ip": ip,
            "dpid": dpid,
            "port": port,
        }
        self.network_graph.add_host(mac, ip, dpid, port)

        if is_new:
            self.logger.info(
                "[HOST DISCOVERED] MAC=%s IP=%s SWITCH=%016x PORT=%d",
                mac,
                ip,
                dpid,
                port,
            )
            self.display_topology_summary()

    # -----------------------------------------------------
    # Packet-In dispatcher
    # -----------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def packet_in_handler(self, ev):
        msg = ev.msg
        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocol(ethernet.ethernet)

        if eth is None:
            return

        # LLDP must be handled before the topology readiness test.
        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            self.lldp_discovery.handle_packet(msg)
            return

        # Avoid learning/forwarding until all expected links and ports exist.
        if not self.topology_ready():
            return

        # Learn source hosts from ARP/IPv4 frames.
        self.host_discovery.handle_packet(msg)

        if eth.ethertype == ether_types.ETH_TYPE_ARP:
            self.arp_handler.handle_packet(msg)
            return

        if eth.ethertype == ether_types.ETH_TYPE_IP:
            self.packet_forwarding.handle_packet(msg)
            return

    # -----------------------------------------------------
    # Topology summary
    # -----------------------------------------------------
    def display_topology_summary(self):
        summary = self.network_graph.get_summary()
        self.logger.info(
            "[TOPOLOGY] Switches=%d | Inter-switch links=%d "
            "| Hosts=%d | Access links=%d | Total links=%d",
            summary["switches"],
            summary["inter_switch_links"],
            summary["hosts"],
            summary["access_links"],
            summary["total_links"],
        )
