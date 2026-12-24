#!/usr/bin/env python3
"""Garde-fous du reroutage, verifies sans Mininet, en quelques secondes.

Le vrai module de congestion recoit des mesures inventees, sur un petit
graphe : deux chemins entre h1 et h2.

    h1 - e1_1 (201) - a1_1 (101) ou a1_2 (102) - e1_2 (202) - h2

Usage : python3 tests/test_safeguards.py
"""
import logging
import os
import sys
import time
from types import SimpleNamespace

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.update(SDN_LINK_CAPACITY='10', SDN_PREDICT='0', SDN_REROUTE='1')

from controller.routing.congestion import CongestionControl
from controller.routing.packet_forwarding import PacketForwarding
from controller.topology.network_graph import NetworkGraph

H1, H2 = '00:00:00:00:00:01', '00:00:00:00:00:02'
results = []


def check(name, ok, detail=''):
    results.append(ok)
    print('   %s  %s  %s' % ('OK   ' if ok else 'ECHEC', name, detail))


class Network:
    """Ce que le module de congestion utilise du controleur."""

    PATH_COOKIE = 0x100

    def __init__(self):
        self.logger = logging.getLogger('test')
        self.events = []
        self.network_graph = graph = NetworkGraph()
        for edge in (201, 202):
            for port, agg in ((1, 101), (2, 102)):
                graph.add_inter_switch_link(edge, port, agg, edge - 200)
        graph.add_host(H1, '10.0.0.1', 201, 3)
        graph.add_host(H2, '10.0.0.2', 202, 3)
        self.hosts = {H1: {'ip': '10.0.0.1'}, H2: {'ip': '10.0.0.2'}}
        self.datapaths = {d: SimpleNamespace(id=d) for d in (101, 102, 201, 202)}
        self.telemetry = SimpleNamespace(
            rates={}, record_event=lambda kind, detail: self.events.append((kind, detail)))
        self.packet_forwarding = PacketForwarding(self)
        self.packet_forwarding.install_path = lambda hops, fields: None
        self.congestion = CongestionControl(self)
        self.congestion.request_flows = lambda datapath: None

    def flow(self, port):
        return {'eth_src': H1, 'eth_dst': H2, 'ip_proto': 17, 'udp_src': port, 'udp_dst': 5006}

    def first_link(self, fields):
        """Port de e1_1 choisi par l'ECMP pour ce flux."""
        paths = self.packet_forwarding.shortest_paths(H1, H2)
        return self.packet_forwarding.path_links(self.packet_forwarding.select_path(paths, fields))[0]

    def measure(self, loads, flows=(), age=0.0):
        """loads : {(switch, port): Mb/s}. flows : [(champs, port, Mb/s)] sur e1_1."""
        now = time.monotonic()
        for dpid in self.datapaths:
            for port, _, _ in self.network_graph.links_of(dpid):
                self.telemetry.rates[dpid, port] = {
                    'tx_mbps': loads.get((dpid, port), 0.0), 'updated': now - age}
        self.congestion.samples[201] = [
            (now - 2, {tuple(sorted(f.items())): (p, 0) for f, p, _ in flows}),
            (now, {tuple(sorted(f.items())): (p, rate * 2e6 / 8) for f, p, rate in flows})]

    def kinds(self):
        return [kind for kind, _ in self.events]


def colliding():
    """Reseau avec deux flux places par l'ECMP sur le meme lien."""
    net = Network()
    # Premier passage : le module prend connaissance du graphe
    net.measure({})
    net.congestion.check()
    first = net.flow(21000)
    link = net.first_link(first)
    second = next(f for f in map(net.flow, range(21001, 21100)) if net.first_link(f) == link)
    other = (201, 3 - link[1])
    return net, first, second, link, other


def overload(net, first, second, link, other, busy=0.0, age=0.0, rounds=3):
    for _ in range(rounds):
        net.measure({link: 9.8, other: busy}, [(first, link[1], 6.5), (second, link[1], 6.5)], age)
        net.congestion.check()


print('== Garde-fous du reroutage ==')

net, *rest = colliding()
overload(net, *rest, rounds=2)
check('1. Une pointe de 2 s est ignoree', net.kinds() == [], str(net.kinds()))
overload(net, *rest, rounds=1)
check('1. Une surcharge de 3 s deplace un flux', net.kinds() == ['CONGESTION', 'REROUTE'], str(net.kinds()))
overload(net, *rest, rounds=3)
check('2. Un seul flux deplace a la fois', net.kinds().count('REROUTE') == 1)

first, second, link, other = rest
net.congestion.hold_until = 0
net.measure({link: 6.5, other: 6.5})
net.congestion.check()
check('3. Effet du deplacement verifie', 'VERIFIED' in net.kinds(), str(net.events[-1]))

net, *rest = colliding()
overload(net, *rest)
net.congestion.hold_until = 0
overload(net, *rest, rounds=1)
check('3. Deplacement sans effet signale', 'NO_EFFECT' in net.kinds(), str(net.kinds()))

net, *rest = colliding()
overload(net, *rest, age=10, rounds=5)
check('4. Mesures perimees : aucune decision', net.kinds() == [], str(net.kinds()))

net, *rest = colliding()
overload(net, *rest, rounds=2)
link, other = rest[2:]
peer = next(p for port, p, _ in net.network_graph.links_of(201) if port == other[1])
fresh = net.congestion.fresh
net.congestion.fresh = lambda l: l != (peer, 2) and fresh(l)
overload(net, *rest, rounds=1)
check('4. Pas de deplacement vers un chemin non mesure', net.kinds() == ['CONGESTION'], str(net.kinds()))

net, *rest = colliding()
overload(net, *rest, busy=9.8, rounds=6)
check('5. Saturation signalee une fois', net.kinds().count('SATURATION') == 1 and 'REROUTE' not in net.kinds(),
      str(net.kinds()))

net, first, *_ = colliding()
forwarding = net.packet_forwarding
path = forwarding.shortest_paths(H1, H2)[0]
version = net.network_graph.version
net.network_graph.remove_link(201, 1)
check('6. Proposition rejetee si le graphe a change', forwarding.reroute(first, path, version) is False)

print('== Repli sur le mode reactif ==')
from controller.routing.prediction import LoadPredictor

os.environ['SDN_PREDICT'] = '1'


def alerts(predictor, count, right):
    """count alertes sur un lien charge a 75 % ; right : suivies d'une surcharge."""
    for _ in range(count):
        predictor.forget(['lien'])
        for load in [0.75] * predictor.window + ([0.95] if right else [0.75] * predictor.horizon):
            predictor.observe('lien', load)


predictor = LoadPredictor(logging.getLogger('test'))
alerts(predictor, 9, right=False)
check('7. 9 fausses alertes : trop peu pour juger', predictor.trusted)
alerts(predictor, 1, right=False)
check('7. 10 fausses alertes : mode reactif', not predictor.trusted and not predictor.warns('lien'))
alerts(predictor, 10, right=True)
check('7. Alertes justes : prediction reprise', predictor.trusted)
predictor.forget(['lien'])
for load in [0.75] * 7:
    predictor.observe('lien', load)
predictor.forget(['lien'])
check('7. Alerte suivie d\'un deplacement : non comptee', len(predictor.checks) == 0 and not predictor.announced)

from controller.monitoring.queues import QueueReader

queues = QueueReader(logging.getLogger('test'))
sample = lambda drops: [{'kind': 'tbf', 'dev': 'e1_1-eth2', 'root': True, 'drops': drops, 'qlen': 12},
                        {'kind': 'pfifo', 'dev': 'e1_1-eth2', 'parent': '10:3', 'drops': drops, 'qlen': 12}]
queues.update(sample(100))
first = dict(queues.drops)
queues.update(sample(130))
check('8. Pertes des files comptees par seconde', first == {('e1_1', 2): 0} and queues.drops == {('e1_1', 2): 30})

print('Reussis : %d/%d' % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
