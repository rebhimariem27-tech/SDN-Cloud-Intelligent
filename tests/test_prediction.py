#!/usr/bin/env python3
"""Test de la prediction dans Mininet : reroutage reactif puis predictif.

Quatre fois de suite, entre des pods differents, deux flux places par l'ECMP
sur le meme chemin montent ensemble de 4 a 13 Mb/s, pour 10 Mb/s de capacite.
Sans prediction, le controleur attend la congestion. Avec, il doit deplacer
un flux avant les pertes.

Usage : sudo python3 tests/test_prediction.py [--python CHEMIN]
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
PAIRS = (('h1', 'h16'), ('h5', 'h12'), ('h9', 'h8'), ('h13', 'h4'))
# Debit de chaque flux : 2 Mb/s, montee en 4 s, puis 6,5 Mb/s
START, RAMP, END = 10, 4, 26
STAGGER = 9
POINTS = '0:2,%d:2,%d:6.5,%d:6.5' % (START, START + RAMP, END)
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
    print('\n== %s ==' % name)
    limit_links(net, CAPACITY)
    pairs = [(net.get(a), net.get(b)) for a, b in PAIRS]
    for a, b in pairs:
        loss(a, b.IP())
        loss(b, a.IP())
    total = END + STAGGER * (len(pairs) - 1)
    sinks = [b.popen(['python3', TOOL, 'receive', str(total + 5)], stdout=subprocess.PIPE) for _, b in pairs]
    time.sleep(1)
    print('   4 montees de 4 a 13 Mb/s en %d s, une toutes les %d s...' % (RAMP, STAGGER), flush=True)
    sources = []
    for i, (a, b) in enumerate(pairs):
        ports = [str(p) for p in colliding_ports(a.MAC(), b.MAC())]
        sources.append(a.popen(['python3', TOOL, 'profile', b.IP(), POINTS] + ports, stdout=subprocess.PIPE))
        if i < len(pairs) - 1:
            time.sleep(STAGGER)
    sent = [json.loads(s.communicate(timeout=END + 30)[0].decode()) for s in sources]
    received = [json.loads(s.communicate(timeout=total + 30)[0].decode()) for s in sinks]

    lost_total, seconds_total, worst = 0, 0, 0.0
    print('   Trajet        Paquets perdus  Secondes avec pertes  Delai maximal')
    for (a, b), out, flows in zip(PAIRS, sent, received):
        lost = seconds = 0
        delays = [0.0]
        for second, count in out.items():
            cells = [flow[second] for flow in flows.values() if second in flow]
            missing = 2 * count - sum(n for n, _ in cells)
            lost += missing
            seconds += missing > 0
            delays += [d for _, d in cells]
        print('   %-3s -> %-3s   %12d  %20d  %10.1f ms' % (a, b, lost, seconds, max(delays)))
        lost_total, seconds_total, worst = lost_total + lost, seconds_total + seconds, max(worst, *delays)
    packets = 2 * sum(sum(out.values()) for out in sent)
    summary[name] = lost_total, 100 * lost_total / packets, seconds_total, worst

    log = log_text()
    for line in re.findall(r'\[(?:PREDICTION|REROUTE)\] .*(?:expected within|via).*', log):
        print('  ', line)
    check('%s : aucun lien declare en panne' % name, '[LINK DOWN]' not in log)
    check('%s : 4 montees, 4 a 6 deplacements' % name, 4 <= log.count('[REROUTE]') <= 6,
          '%d deplacement(s)' % log.count('[REROUTE]'))
    return log


def reactive(net):
    log = run_tests(net, 'Reactif')
    check('Reactif : aucune prevision', 'expected within' not in log)
    check('Reactif : pertes avant le reroutage', summary['Reactif'][0] > 0, '%d paquets' % summary['Reactif'][0])


def predictive(net):
    log = run_tests(net, 'Predictif')
    check('Predictif : congestions annoncees', log.count('expected within') >= 4)
    check('Predictif : moins de pertes', summary['Predictif'][0] < summary['Reactif'][0] / 2,
          '%d paquets contre %d' % (summary['Predictif'][0], summary['Reactif'][0]))


if __name__ == '__main__':
    if not os.path.exists(os.path.join(base.REPO, 'prediction', 'model.json')):
        sys.exit('Modele absent : lancer prediction/collect.py puis prediction/train.py')
    env = {'SDN_LINK_CAPACITY': CAPACITY}
    base.main(tests=reactive, env=dict(env, SDN_PREDICT=0))
    if 'Reactif' not in summary:
        sys.exit(1)
    time.sleep(2)
    code = base.main(tests=predictive, env=dict(env, SDN_PREDICT=1))
    print('\n===== COMPARAISON (4 montees de trafic) =====')
    print('%-12s %15s %9s %22s %15s' % ('', 'Paquets perdus', 'Pertes', 'Secondes avec pertes', 'Delai maximal'))
    for name, (lost, share, seconds, delay) in summary.items():
        print('%-12s %15d %7.2f %% %22d %12.1f ms' % (name, lost, share, seconds, delay))
    sys.exit(code)
