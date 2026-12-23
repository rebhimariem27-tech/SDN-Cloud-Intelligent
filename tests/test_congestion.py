#!/usr/bin/env python3
"""Test de la congestion dans Mininet, sans puis avec reroutage.

Deux gros flux de h1 vers h16 sont places par l'ECMP sur le meme chemin,
qui ne peut pas les porter ensemble.

Usage : sudo python3 tests/test_congestion.py [--python CHEMIN]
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
MBPS = 6.5
SECONDS = 30
# Fenetre de mesure, une fois le reroutage termine
WINDOW = range(18, 28)
summary = {}


def colliding_ports(src_mac, dst_mac):
    """Deux ports source places par l'ECMP sur le meme chemin."""
    def path(port):
        key = '%s|%s|17|%d|%d' % (src_mac, dst_mac, port, traffic.PORT)
        return zlib.crc32(key.encode()) % 4
    first = 21000
    return first, next(p for p in range(first + 1, first + 100) if path(p) == path(first))


def run_tests(net, name):
    from topology.link_capacity import limit_links
    h1, h16 = net.get('h1', 'h16')
    print('\n== %s ==' % name)
    check('%s : 64 interfaces limitees' % name, limit_links(net, CAPACITY) == 64)
    loss(h1, h16.IP())
    loss(h16, h1.IP())
    ports = colliding_ports(h1.MAC(), h16.MAC())
    print('   2 flux de %s Mb/s sur un chemin de %d Mb/s, pendant %d s' % (MBPS, CAPACITY, SECONDS))

    sink = h16.popen(['python3', TOOL, 'receive', str(SECONDS + 4)], stdout=subprocess.PIPE)
    time.sleep(1)
    source = h1.popen(['python3', TOOL, 'send', h16.IP(), str(SECONDS), str(MBPS)] + [str(p) for p in ports])
    source.wait(timeout=SECONDS + 15)
    flows = json.loads(sink.communicate(timeout=20)[0].decode())

    sent = traffic.packets_per_second(MBPS) * len(ports)
    print('   Seconde  Recu (Mb/s)  Pertes  Delai')
    cells = {}
    for second in range(SECONDS):
        found = [flow[str(second)] for flow in flows.values() if str(second) in flow]
        count = sum(n for n, _ in found)
        delay = sum(n * d for n, d in found) / count if count else 0
        cells[second] = count, delay
        if second % 3 == 0:
            print('   %5d    %8.2f    %4.0f %%  %6.1f ms' % (
                second, count * traffic.FRAME * 8 / 1e6, max(0, 100 * (1 - count / sent)), delay))
    count = sum(cells[s][0] for s in WINDOW)
    lost = max(0.0, 100 * (1 - count / (sent * len(WINDOW))))
    delay = sum(cells[s][0] * cells[s][1] for s in WINDOW) / max(count, 1)
    summary[name] = count * traffic.FRAME * 8 / 1e6 / len(WINDOW), lost, delay

    log = log_text()
    check('%s : congestion detectee' % name, '[CONGESTION] e1_1 -> ' in log)
    check('%s : aucun lien declare en panne' % name, '[LINK DOWN]' not in log)
    for line in re.findall(r'\[REROUTE\].*', log):
        print('  ', line)
    return lost, delay, log


def without(net):
    lost, _, log = run_tests(net, 'Sans reroutage')
    check('Sans reroutage : pertes', lost > 10, '%.1f %%' % lost)
    check('Sans reroutage : aucun flux deplace', '[REROUTE]' not in log)


def with_rerouting(net):
    lost, delay, log = run_tests(net, 'Avec reroutage')
    check('Avec reroutage : flux deplace', '[REROUTE]' in log)
    check('Avec reroutage : pertes supprimees', lost < 1, '%.1f %%' % lost)
    check('Avec reroutage : delai reduit', delay < summary['Sans reroutage'][2] / 2, '%.1f ms' % delay)
    moves = log.count('[REROUTE]')
    check('Avec reroutage : pas d\'oscillation', moves <= 2, '%d deplacement(s)' % moves)


if __name__ == '__main__':
    # La prediction a son propre test
    env = {'SDN_LINK_CAPACITY': CAPACITY, 'SDN_PREDICT': 0}
    base.main(tests=without, env=dict(env, SDN_REROUTE=0))
    if 'Sans reroutage' not in summary:
        sys.exit(1)
    time.sleep(2)
    code = base.main(tests=with_rerouting, env=dict(env, SDN_REROUTE=1))
    print('\n===== COMPARAISON (secondes %d a %d) =====' % (WINDOW[0], WINDOW[-1]))
    print('%-16s %12s %9s %9s' % ('', 'Recu', 'Pertes', 'Delai'))
    for name, (mbps, lost, delay) in summary.items():
        print('%-16s %7.2f Mb/s %7.1f %% %6.1f ms' % (name, mbps, lost, delay))
    print('Envoye : %.2f Mb/s' % (2 * MBPS))
    sys.exit(code)
