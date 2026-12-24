#!/usr/bin/env python3
"""Test des pannes de bout en bout dans Mininet.

Demarre le controleur et le reseau, provoque des pannes pendant un ping
de h1 vers h16, mesure la coupure, puis arrete tout.

Usage : sudo python3 tests/test_failures.py [--python CHEMIN]
"""
import re
import subprocess
import sys
import time

sys.dont_write_bytecode = True

import test_arp as base
from test_arp import check, log_text, loss

PING_INTERVAL = 0.1
measures = []


def last_topology():
    """Dernier etat (switches, liens) affiche par le controleur."""
    found = re.findall(r'Switches=(\d+) \| Inter-switch links=(\d+)', log_text())
    return tuple(map(int, found[-1])) if found else None


def wait_topology(switches, links, timeout=40):
    end = time.time() + timeout
    while time.time() < end:
        if last_topology() == (switches, links):
            return True
        time.sleep(0.5)
    return False


def active_path(net):
    """Switches du dernier chemin choisi de h1 vers h16."""
    names = {int(s.dpid, 16): s for s in net.switches}
    h1, h16 = net.get('h1').MAC(), net.get('h16').MAC()
    found = re.findall(r'\[SELECTED PATH\] host:%s -> (.*) -> host:%s' % (h1, h16), log_text())
    return [names[int(d, 16)] for d in re.findall(r'switch:([0-9a-f]+)', found[-1])]


def outage(net, name, action, duration, limit):
    """Lance un ping continu, provoque la panne et mesure la coupure."""
    h1, h16 = net.get('h1'), net.get('h16')
    ping = h1.popen(['ping', '-i', str(PING_INTERVAL), '-w', str(duration), h16.IP()],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    time.sleep(2)
    action()
    out = ping.communicate(timeout=duration + 10)[0].decode()
    seqs = [int(n) for n in re.findall(r'bytes from .*icmp_seq=(\d+)', out)]
    sent = re.search(r'(\d+) packets transmitted', out)
    sent = int(sent.group(1)) if sent else 0
    if not seqs or sent - seqs[-1] > 10:
        check(name, False, 'pas de reprise en %d s' % duration)
        return
    cut = max((b - a - 1 for a, b in zip(seqs, seqs[1:])), default=0) * PING_INTERVAL
    measures.append((name, cut))
    check(name, cut <= limit, 'coupure %.1f s (maximum accepte : %d s)' % (cut, limit))


def ping_all(net, name):
    lost = net.pingAll()
    check(name, lost == 0, '%.0f%% de perte' % lost)


def stop_switch(switch):
    """Arrete un switch, qui peut ensuite etre relance avec start().

    Pas de switch.stop() : avec Containernet, il ferme aussi le terminal du
    switch, et start() n'a alors plus d'effet.
    """
    switch.cmd('ovs-vsctl del-br', switch)


def link_between(a, b):
    return a.connectionsTo(b)[0]


def run_tests(net):
    h1, h3, h16 = net.get('h1', 'h3', 'h16')
    print('\n== Tests ==')
    ping_all(net, 'pingall avant les pannes')

    print('\n-- Lien coupe --')
    loss(h1, h16.IP())
    edge, agg = active_path(net)[:2]
    print('   Panne : lien %s <-> %s' % (edge, agg))
    outage(net, '1. Lien coupe',
           lambda: net.configLinkStatus(edge.name, agg.name, 'down'), 10, 3)
    check('1. Lien retire', wait_topology(20, 31), str(last_topology()))
    ping_all(net, '1. pingall avec un lien en moins')
    net.configLinkStatus(edge.name, agg.name, 'up')
    check('2. Lien retabli', wait_topology(20, 32), str(last_topology()))
    ping_all(net, '2. pingall apres le retour')

    print('\n-- Panne silencieuse : le port reste actif --')
    loss(h1, h16.IP())
    agg, core = active_path(net)[1:3]
    ends = list(zip((agg, core), link_between(agg, core)))
    print('   Panne : lien %s <-> %s' % (agg, core))

    def silence():
        for switch, intf in ends:
            switch.cmd('tc qdisc add dev %s root netem loss 100%%' % intf)
    outage(net, '3. Panne silencieuse', silence, 20, 12)
    check('3. Lien retire', wait_topology(20, 31), str(last_topology()))
    for switch, intf in ends:
        switch.cmd('tc qdisc del dev %s root' % intf)
    check('3. Lien retabli', wait_topology(20, 32), str(last_topology()))

    print('\n-- Switch core arrete --')
    loss(h1, h16.IP())
    core = active_path(net)[2]
    print('   Panne : switch %s' % core)
    outage(net, '4. Switch core arrete', lambda: stop_switch(core), 15, 5)
    ping_all(net, '4. pingall sans ce switch')
    core.start(net.controllers)
    check('4. Switch core relance', wait_topology(20, 32), str(last_topology()))

    print('\n-- Switch edge arrete --')
    edge = net.get('e1_1')
    loss(h16, h1.IP())
    stop_switch(edge)
    check('5. e1_1 detecte arrete', wait_topology(19, 30), str(last_topology()))
    lost = loss(h3, h16.IP())
    check('5. Les autres hotes communiquent', lost == 0, '%.0f%% de perte' % lost)
    lost = loss(h16, h1.IP())
    check('5. h1 est isole', lost == 100, '%.0f%% de perte' % lost)
    edge.start(net.controllers)
    check('5. e1_1 relance', wait_topology(20, 32), str(last_topology()))
    time.sleep(2)
    ping_all(net, '5. pingall final')

    print('\n===== TEMPS DE COUPURE (h1 -> h16, precision %.1f s) =====' % PING_INTERVAL)
    for name, cut in measures:
        print('%-28s %.1f s' % (name, cut))
    for line in re.findall(r'\[RECOVERY\].*', log_text()):
        print(line)


if __name__ == '__main__':
    sys.exit(base.main(tests=run_tests))
