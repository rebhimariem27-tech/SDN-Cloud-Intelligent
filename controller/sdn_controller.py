#!/usr/bin/env python3
"""Fat-Tree SDN controller for os-ken / OpenFlow 1.3."""

import os
import sys
import time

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

from controller.discovery.lldp_discovery import EventLinkCheck, LLDPDiscovery
from controller.discovery.host_discovery import HostDiscovery
from controller.topology.network_graph import NetworkGraph
from controller.routing.arp_handler import ARPHandler
from controller.routing.congestion import CongestionControl
from controller.routing.packet_forwarding import PacketForwarding
from controller.monitoring.telemetry import (
    EventTelemetryTick,
    Telemetry,
    switch_name,
)


class FatTreeController(app_manager.OSKenApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    EXPECTED_SWITCHES = 20
    EXPECTED_INTER_SWITCH_LINKS = 32
    EXPECTED_PORTS_PER_SWITCH = 4

    # Cookie of the path rules installed in table 1
    PATH_COOKIE = 0x100

    # Each switch sends at most this many unknown packets per second to the
    # controller, after a burst of this size. Without a limit, a few flows
    # that start together fill its queue, LLDP packets wait behind them, and
    # healthy links seem down. LLDP and ARP are not limited.
    MISS_METER = 1
    MISS_RATE = 100
    MISS_BURST = 100

    # A link is removed after this many LLDP cycles (2 s each)
    # without receiving LLDP at one of its two ends
    LINK_TIMEOUT_CYCLES = 4

    # Minimum delay between two searches for the same unknown host
    HOST_SEARCH_INTERVAL = 1.0

    # Above this delay, the network was idle: the time before the
    # next packet does not measure a recovery
    MAX_RECOVERY_TIME = 10.0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # DPID -> OpenFlow datapath
        self.datapaths = {}
        self._last_topology_status = None

        # True once the complete topology has been discovered. The
        # network then keeps working when a switch or a link fails.
        self._topology_completed = False

        # DPID -> {port_no: port_description}
        self.switch_ports = {}

        # Temporary storage for multipart port-description replies.
        # DPID -> {port_no: port_description}
        self._port_desc_pending = {}

        # Set of (DPID, port_no) known to be inter-switch ports
        self.link_ports = set()

        # (DPID, port_no) -> last LLDP cycle in which it received LLDP
        self.link_seen = {}
        self.lldp_cycle = 0

        # Time of the last failure, until a packet is rerouted
        self.failure_time = None

        # Unknown destination MAC -> time of the last search
        self.host_searches = {}

        # MAC -> {ip, dpid, port}
        self.hosts = {}

        self.network_graph = NetworkGraph()

        self.lldp_discovery = LLDPDiscovery(self)
        self.host_discovery = HostDiscovery(self)
        self.arp_handler = ARPHandler(self)
        self.packet_forwarding = PacketForwarding(self)
        self.telemetry = Telemetry(self)
        self.congestion = CongestionControl(self)

        self.discovery_thread = hub.spawn(
            self.lldp_discovery.discovery_loop
        )
        self.port_refresh_thread = hub.spawn(
            self.port_discovery_loop
        )
        self.telemetry_thread = hub.spawn(self.telemetry.loop)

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
        self.telemetry.record_event("SWITCH_UP", switch_name(dpid))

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

        # Table 0: send LLDP packets to the controller.
        self.add_flow(
            datapath,
            table_id=0,
            priority=400,
            match=parser.OFPMatch(
                eth_type=ether_types.ETH_TYPE_LLDP
            ),
            instructions=controller_instructions,
        )

        # Table 0: send ARP packets to the controller.
        self.add_flow(
            datapath,
            table_id=0,
            priority=300,
            match=parser.OFPMatch(eth_type=ether_types.ETH_TYPE_ARP),
            instructions=controller_instructions,
        )

        # Table 0 table-miss: continue processing in table 1.
        self.add_flow(
            datapath,
            table_id=0,
            priority=0,
            match=parser.OFPMatch(),
            instructions=[parser.OFPInstructionGotoTable(1)],
        )

        # Table 1 table-miss: send unknown packets to the controller, within
        # the limit of a meter. A switch that reconnects may still have it.
        datapath.send_msg(parser.OFPMeterMod(
            datapath, ofproto.OFPMC_DELETE, 0, self.MISS_METER
        ))
        datapath.send_msg(parser.OFPMeterMod(
            datapath, ofproto.OFPMC_ADD,
            ofproto.OFPMF_PKTPS | ofproto.OFPMF_BURST, self.MISS_METER,
            [parser.OFPMeterBandDrop(self.MISS_RATE, self.MISS_BURST)]
        ))
        self.add_flow(
            datapath,
            table_id=1,
            priority=0,
            match=parser.OFPMatch(),
            instructions=[
                parser.OFPInstructionMeter(
                    self.MISS_METER, ofproto.OFPIT_METER
                )
            ] + controller_instructions,
        )

        self.logger.info(
            "[PIPELINE] Tables 0 and 1 initialized on %016x",
            dpid,
        )

        # Request physical port descriptions.
        self.request_port_descriptions(datapath)

    def request_port_descriptions(self, datapath):
        """Request the current physical port descriptions from a switch."""
        parser = datapath.ofproto_parser
        request = parser.OFPPortDescStatsRequest(datapath, 0)
        datapath.send_msg(request)

    def port_discovery_loop(self):
        """Periodically refresh port descriptions every five seconds."""
        while True:
            for datapath in list(self.datapaths.values()):
                try:
                    self.request_port_descriptions(datapath)
                except Exception as exc:
                    self.logger.warning(
                        "[PORT REFRESH ERROR] DPID=%016x Error=%s",
                        datapath.id,
                        exc,
                    )
            hub.sleep(5)

    # -----------------------------------------------------
    # Initial topology readiness gate
    # -----------------------------------------------------
    def topology_ready(self):
        summary = self.network_graph.get_summary()

        missing_ports = {
            f"{dpid:016x}": len(self.switch_ports.get(dpid, {}))
            for dpid in self.datapaths
            if len(self.switch_ports.get(dpid, {}))
            < self.EXPECTED_PORTS_PER_SWITCH
        }

        ready = (
            len(self.datapaths) == self.EXPECTED_SWITCHES
            and summary["switches"] == self.EXPECTED_SWITCHES
            and summary["inter_switch_links"]
            == self.EXPECTED_INTER_SWITCH_LINKS
            and not missing_ports
        )

        status = (
            len(self.datapaths),
            summary["switches"],
            summary["inter_switch_links"],
            tuple(sorted(missing_ports.items())),
        )

        if ready:
            self._topology_completed = True

        if status != self._last_topology_status:
            if ready:
                self.logger.info(
                    "[TOPOLOGY READY] Switches=%d | Links=%d",
                    summary["switches"],
                    summary["inter_switch_links"],
                )
            else:
                self.logger.warning(
                    "[TOPOLOGY %s] "
                    "Datapaths=%d/%d | "
                    "Switches=%d/%d | "
                    "Links=%d/%d | "
                    "Missing ports=%s",
                    "DEGRADED" if self._topology_completed
                    else "NOT READY",
                    len(self.datapaths),
                    self.EXPECTED_SWITCHES,
                    summary["switches"],
                    self.EXPECTED_SWITCHES,
                    summary["inter_switch_links"],
                    self.EXPECTED_INTER_SWITCH_LINKS,
                    missing_ports,
                )

            self._last_topology_status = status

        return self._topology_completed

    # -----------------------------------------------------
    # Port discovery
    # -----------------------------------------------------
    @set_ev_cls(
        ofp_event.EventOFPPortDescStatsReply,
        [CONFIG_DISPATCHER, MAIN_DISPATCHER],
    )
    def port_desc_stats_reply_handler(self, ev):
        datapath = ev.msg.datapath
        dpid = datapath.id

        # A multipart reply may contain several chunks. Accumulate all chunks
        # until the switch indicates that the final reply has been received.
        pending = self._port_desc_pending.setdefault(dpid, {})

        for port in ev.msg.body:
            if port.port_no < datapath.ofproto.OFPP_MAX:
                pending[port.port_no] = port

        # OFPMPF_REPLY_MORE is set while additional reply messages are pending.
        more_flag = getattr(
            datapath.ofproto,
            "OFPMPF_REPLY_MORE",
            1,
        )
        more = bool(getattr(ev.msg, "flags", 0) & more_flag)

        if more:
            return

        # The multipart response is complete: publish the collected ports.
        previous = self.switch_ports.get(dpid, {})
        self.switch_ports[dpid] = pending
        self._port_desc_pending.pop(dpid, None)

        # Safety net if a port status message was missed.
        for port_no in set(previous) | set(pending):
            self.port_updated(datapath, port_no, previous.get(port_no))

        self.logger.info(
            "[PORT DISCOVERY] Switch=%016x Ports=%d",
            dpid,
            len(self.switch_ports[dpid]),
        )

    # -----------------------------------------------------
    # Port state changes
    # -----------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPPortStatus, MAIN_DISPATCHER)
    def port_status_handler(self, ev):
        datapath = ev.msg.datapath
        port = ev.msg.desc
        ports = self.switch_ports.get(datapath.id)

        if ports is None or port.port_no >= datapath.ofproto.OFPP_MAX:
            return

        previous = ports.get(port.port_no)

        if ev.msg.reason == datapath.ofproto.OFPPR_DELETE:
            ports.pop(port.port_no, None)
        else:
            ports[port.port_no] = port

        self.port_updated(datapath, port.port_no, previous)

    @staticmethod
    def port_is_up(port):
        return (
            port is not None
            and not port.config & ofproto_v1_3.OFPPC_PORT_DOWN
            and not port.state & ofproto_v1_3.OFPPS_LINK_DOWN
        )

    def port_updated(self, datapath, port_no, previous):
        """React to a port that went down or came back."""
        dpid = datapath.id
        port = self.switch_ports.get(dpid, {}).get(port_no)

        if not self.port_is_up(port):
            self.remove_link(dpid, port_no, "port down")
        elif (dpid, port_no) in self.link_ports and not self.port_is_up(
            previous
        ):
            # Rediscover the link without waiting for the next cycle.
            self.lldp_discovery.send_lldp(datapath, port)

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
            # The switch may already have reconnected: ignore the end
            # of its previous session.
            if self.datapaths.get(dpid) is not datapath:
                return

            self.logger.warning(
                "[SWITCH DISCONNECTED] DPID=%016x",
                dpid,
            )
            self.telemetry.record_event("SWITCH_DOWN", switch_name(dpid))
            self.telemetry.forget_switch(dpid)
            self.datapaths.pop(dpid)
            ports = self.switch_ports.pop(dpid, {})
            self._port_desc_pending.pop(dpid, None)

            for port_no in ports:
                self.remove_link(dpid, port_no, "switch disconnected")

            # link_ports is kept: when the switch returns, its links
            # must not be mistaken for host ports.
            self.network_graph.remove_switch(dpid)
            self.display_topology_summary()

            for mac, host in list(self.hosts.items()):
                if host["dpid"] == dpid:
                    del self.hosts[mac]

            # Every switch left: the next network may be different.
            if not self.datapaths:
                self._topology_completed = False
                self.link_ports.clear()
                self.link_seen.clear()
                self.failure_time = None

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
        self.link_seen[(dst_dpid, dst_port)] = self.lldp_cycle

        # Ignore LLDP packets sent just before a failure.
        for dpid, port_no in ((src_dpid, src_port), (dst_dpid, dst_port)):
            if not self.port_is_up(
                self.switch_ports.get(dpid, {}).get(port_no)
            ):
                return

        # The link must work in both directions.
        opposite = self.link_seen.get((src_dpid, src_port))
        if (
            opposite is None
            or self.lldp_cycle - opposite >= self.LINK_TIMEOUT_CYCLES
        ):
            return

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
            self.telemetry.record_event(
                "LINK_UP",
                f"{switch_name(src_dpid)} - {switch_name(dst_dpid)}",
            )
            self.display_topology_summary()

    # -----------------------------------------------------
    # Failure handling
    # -----------------------------------------------------
    def remove_link(self, dpid, port_no, reason):
        """Forget a failed link and release the paths that used it."""
        self.link_seen.pop((dpid, port_no), None)
        peer = self.network_graph.remove_link(dpid, port_no)

        if peer is None:
            return

        self.link_seen.pop(peer, None)
        self.logger.warning(
            "[LINK DOWN] %016x:%d <--> %016x:%d | %s",
            dpid,
            port_no,
            peer[0],
            peer[1],
            reason,
        )
        self.telemetry.record_event(
            "LINK_DOWN",
            f"{switch_name(dpid)} - {switch_name(peer[0])} ({reason})",
        )
        self.display_topology_summary()

        # The next packet of each flow triggers a new path.
        self.delete_path_flows()
        self.failure_time = time.monotonic()

    @set_ev_cls(EventLinkCheck)
    def link_check_handler(self, ev):
        """Remove the links that no longer carry LLDP.

        Ages are counted in cycles, not in seconds, so that a slow
        controller does not declare healthy links down.
        """
        self.lldp_cycle += 1

        for (dpid, port_no), seen in list(self.link_seen.items()):
            if self.lldp_cycle - seen >= self.LINK_TIMEOUT_CYCLES:
                self.remove_link(dpid, port_no, "no LLDP received")

    def report_recovery(self, msg, src_mac, dst_mac):
        """Log the delay between a failure and the first rerouted packet."""
        if self.failure_time is None:
            return

        elapsed = time.monotonic() - self.failure_time

        if elapsed > self.MAX_RECOVERY_TIME:
            self.failure_time = None
        elif (
            (msg.datapath.id, msg.match["in_port"]) not in self.link_ports
            and self.network_graph.has_path(src_mac, dst_mac)
        ):
            self.failure_time = None
            self.logger.info(
                "[RECOVERY] %s -> %s rerouted %.0f ms after detection",
                src_mac,
                dst_mac,
                elapsed * 1000,
            )
            self.telemetry.record_event(
                "RECOVERY",
                f"{self.hosts[src_mac]['ip']} -> "
                f"{self.hosts[dst_mac]['ip']} in {elapsed * 1000:.0f} ms",
            )

    def search_host(self, msg, mac):
        """Send a packet to every access port to locate its destination.

        Needed when an edge switch returns: other hosts still have the
        MAC address in their ARP cache, so they send no ARP request.
        """
        now = time.monotonic()

        if now - self.host_searches.get(mac, float("-inf")) < (
            self.HOST_SEARCH_INTERVAL
        ):
            return

        self.host_searches[mac] = now
        self.logger.info("[HOST SEARCH] Looking for %s", mac)
        self.arp_handler.flood_access_ports(msg)

    # -----------------------------------------------------
    # Host registration
    # -----------------------------------------------------
    def delete_path_flows(self, **fields):
        """Remove the path rules matching the given fields, or all."""
        for datapath in list(self.datapaths.values()):
            parser = datapath.ofproto_parser
            ofproto = datapath.ofproto

            datapath.send_msg(parser.OFPFlowMod(
                datapath=datapath,
                cookie=self.PATH_COOKIE,
                cookie_mask=0xFFFFFFFFFFFFFFFF,
                table_id=1,
                command=ofproto.OFPFC_DELETE,
                out_port=ofproto.OFPP_ANY,
                out_group=ofproto.OFPG_ANY,
                match=parser.OFPMatch(**fields),
            ))

    def delete_host_flows(self, mac):
        """Remove the forwarding rules from and to a host."""
        self.delete_path_flows(eth_src=mac)
        self.delete_path_flows(eth_dst=mac)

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

        self.host_searches.pop(mac, None)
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

        if self.packet_forwarding.forward_again(msg):
            return

        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocol(ethernet.ethernet)

        if eth is None:
            return

        # Handle LLDP before checking whether the topology is ready.
        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            self.lldp_discovery.handle_packet(msg)
            return

        # Do not learn hosts or forward traffic before topology readiness.
        if not self.topology_ready():
            return

        # A labelled packet comes from another switch, not from a host.
        if eth.ethertype == ether_types.ETH_TYPE_MPLS:
            self.packet_forwarding.handle_labelled_packet(msg)
            return

        # Learn source hosts from ARP/IPv4 frames.
        self.host_discovery.handle_packet(msg)

        if eth.ethertype == ether_types.ETH_TYPE_ARP:
            self.arp_handler.handle_packet(msg)
            return

        if eth.ethertype == ether_types.ETH_TYPE_IP:
            src_mac = eth.src.lower()
            dst_mac = eth.dst.lower()
            is_unicast = not int(dst_mac[:2], 16) & 1

            if is_unicast and dst_mac not in self.hosts:
                self.search_host(msg, dst_mac)
                return

            self.packet_forwarding.handle_packet(msg)
            self.report_recovery(msg, src_mac, dst_mac)
            return

    # -----------------------------------------------------
    # Telemetry
    # -----------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPPortStatsReply, MAIN_DISPATCHER)
    def port_stats_reply_handler(self, ev):
        self.telemetry.handle_port_stats(ev.msg)

    @set_ev_cls(EventTelemetryTick)
    def telemetry_tick_handler(self, ev):
        self.congestion.check()
        self.telemetry.publish()

    @set_ev_cls(ofp_event.EventOFPFlowStatsReply, MAIN_DISPATCHER)
    def flow_stats_reply_handler(self, ev):
        self.congestion.handle_flow_stats(ev.msg)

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
