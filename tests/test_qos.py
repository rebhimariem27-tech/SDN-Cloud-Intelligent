#!/usr/bin/env python3
"""Test de la QoS MPLS dans Mininet, sans puis avec.

h1 envoie a h16 un flux prioritaire de 1 Mb/s (DSCP 46), et deux gros flux
normaux de 6,5 Mb/s places par l'ECMP sur le meme chemin de 10 Mb/s. Le
reroutage est coupe, pour ne mesurer que l'effet des files d'attente.

Usage : sudo python3 tests/test_qos.py [--python CHEMIN]
"""
import json
import os
import re
import subprocess
import sys
import time
import zlib

sys.dont_write_bytecode = True

import test_arp as base
import traffic
from test_arp import check, log_text, loss

TOOL = os.path.abspath(traffic.__file__)
CAPACITY = 10
SECONDS = 20
NORMAL, PRIORITY = 6.5, 1
DSCP = 46
summary = {}


def same_path_ports(src_mac, dst_mac, count):
    """Ports source places par l'ECMP sur le meme chemin."""
    def path(port):
        key = '%s|%s|17|%d|%d' % (src_mac, dst_mac, port, traffic.PORT)
        return zlib.crc32(key.encode()) % 4
    return [p for p in range(21000, 21200) if path(p) == path(21000)][:count]


def start(host, *args):
    return host.popen(['python3', TOOL] + [str(a) for a in args], stdout=subprocess.PIPE)


def result(process):
    return json.loads(process.communicate(timeout=SECONDS + 30)[0].decode())


def label_rules(net):
    """{switch: regles MPLS} lues dans les switches."""
    rules = {}
    for switch in net.switches:
        lines = switch.cmd('ovs-ofctl -O OpenFlow13 dump-flows %s table=1' % switch).splitlines()
        found = [line.strip() for line in lines if 'mpls' in line]
        if found:
            rules[switch.name] = found
    return rules


def measure(net, name):
    from topology.link_capacity import limit_links
    print('\n== %s ==' % name)
    limit_links(net, CAPACITY)
    h1, h16 = net.get('h1', 'h16')
    loss(h1, h16.IP())
    ports = same_path_ports(h1.MAC(), h16.MAC(), 3)
    print('   2 flux normaux de %s Mb/s et 1 flux prioritaire de %s Mb/s, pendant %d s...'
          % (NORMAL, PRIORITY, SECONDS), flush=True)
    sink = start(h16, 'receive', SECONDS + 4)
    time.sleep(1)
    normal = start(h1, 'send', h16.IP(), SECONDS, NORMAL, ports[0], ports[1])
    marked = start(h1, 'send', h16.IP(), SECONDS, PRIORITY, ports[2], '--dscp', DSCP)
    time.sleep(SECONDS / 2)
    rules = label_rules(net)
    sent = {'normal': 2 * sum(result(normal).values()), 'prioritaire': sum(result(marked).values())}
    flows = result(sink)
    for kind, group in (('normal', ports[:2]), ('prioritaire', ports[2:])):
        cells = [cell for p in group for cell in flows.get(str(p), {}).values()]
        count = sum(n for n, _ in cells)
        delay = sum(n * d for n, d in cells) / max(count, 1)
        lost = 100 * (1 - count / sent[kind])
        mbps = count * traffic.FRAME * 8 / 1e6 / SECONDS
        summary[name, kind] = mbps, lost, delay
        print('   Flux %-12s recu %5.2f Mb/s, pertes %5.2f %%, delai %5.1f ms' % (kind, mbps, lost, delay))
    check('%s : aucun lien declare en panne' % name, '[LINK DOWN]' not in log_text())
    return rules


def without(net):
    rules = measure(net, 'Sans QoS')
    check('Sans QoS : aucune etiquette MPLS', not rules)
    check('Sans QoS : le flux prioritaire perd des paquets', summary['Sans QoS', 'prioritaire'][1] > 5)


def with_qos(net):
    from test_failures import active_path, wait_topology
    rules = measure(net, 'Avec QoS')
    h1, h16 = net.get('h1', 'h16')
    print('   Regles MPLS du chemin :')
    path = [s.name for s in active_path(net)]
    for name in path:
        for line in rules.get(name, []):
            print('   %-5s %s' % (name, re.sub(r'.*priority=', 'priority=', line)))
    text = {name: ' '.join(lines) for name, lines in rules.items()}
    first, *middle, last = [text.get(name, '') for name in path]
    check('Avec QoS : etiquette ajoutee a l\'entree', 'push_mpls' in first)
    check('Avec QoS : coeur commute par etiquette',
          all('mpls_label=' in t and 'pop_mpls' not in t for t in middle))
    check('Avec QoS : etiquette retiree a la sortie', 'pop_mpls' in last)
    _, lost, delay = summary['Avec QoS', 'prioritaire']
    check('Avec QoS : flux prioritaire sans perte', lost < 0.5, '%.2f %%' % lost)
    check('Avec QoS : delai prioritaire court', delay < summary['Sans QoS', 'prioritaire'][2] / 4, '%.1f ms' % delay)
    check('Avec QoS : le trafic normal passe encore', summary['Avec QoS', 'normal'][0] > 7)
    out = h1.cmd('ping -c 5 -i 0.3 -W 2 -Q 0xb8 -M do -s 1472 %s' % h16.IP())
    check('Avec QoS : paquets de 1500 octets', ' 0% packet loss' in out)

    print('\n-- Panne sur le chemin MPLS --')
    port = same_path_ports(h1.MAC(), h16.MAC(), 4)[3]
    sink = start(h16, 'receive', 10)
    time.sleep(0.5)
    source = start(h1, 'send', h16.IP(), 8, PRIORITY, port, '--dscp', DSCP)
    time.sleep(3)
    agg, core = active_path(net)[1:3]
    net.configLinkStatus(agg.name, core.name, 'down')
    sent = sum(result(source).values())
    received = sum(n for flow in result(sink).values() for n, _ in flow.values())
    cut = 1000 * (sent - received) / traffic.packets_per_second(PRIORITY)
    check('Panne : flux prioritaire retabli', cut < 1000, 'lien %s - %s, coupure %.0f ms' % (agg, core, cut))
    net.configLinkStatus(agg.name, core.name, 'up')
    check('Panne : lien retabli', wait_topology(20, 32))
    for line in re.findall(r'\[LSP\].*', log_text()):
        print('  ', line)


if __name__ == '__main__':
    env = {'SDN_LINK_CAPACITY': CAPACITY, 'SDN_REROUTE': 0, 'SDN_PREDICT': 0}
    base.main(tests=without, env=dict(env, SDN_QOS=0))
    if ('Sans QoS', 'prioritaire') not in summary:
        sys.exit(1)
    time.sleep(2)
    code = base.main(tests=with_qos, env=dict(env, SDN_QOS=1))
    print('\n===== COMPARAISON QoS =====')
    print('%-10s %-12s %12s %10s %10s' % ('', 'Flux', 'Recu', 'Pertes', 'Delai'))
    for (name, kind), (mbps, lost, delay) in summary.items():
        print('%-10s %-12s %7.2f Mb/s %8.2f %% %7.1f ms' % (name, kind, mbps, lost, delay))
    sys.exit(code)
