#!/usr/bin/env python3
"""Comparaison finale de quatre strategies de routage dans Mininet.

Chaque strategie recoit exactement le meme trafic : 8 hotes, un par switch
edge, envoient 4 flux chacun vers un autre pod. Leur debit passe de 4 a
12 Mb/s, un hote apres l'autre, avec des liens de 10 Mb/s. Trois tirages des
ports source sont joues, car l'ECMP en depend. Ensuite, un lien du chemin
utilise est coupe trois fois, pour mesurer la reprise.

Usage : sudo python3 tests/test_comparison.py [--python CHEMIN]
"""
import json
import os
import random
import subprocess
import sys
import time

sys.dont_write_bytecode = True

import test_arp as base
import traffic
from test_arp import check, log_text, loss

TOOL = os.path.abspath(traffic.__file__)
CAPACITY = 10
STRATEGIES = (
    ('Chemin unique', {'SDN_ECMP': 0, 'SDN_REROUTE': 0, 'SDN_PREDICT': 0}),
    ('ECMP', {'SDN_REROUTE': 0, 'SDN_PREDICT': 0}),
    ('ECMP + reactif', {'SDN_PREDICT': 0}),
    ('ECMP + predictif', {}),
)
# Switch edge source i -> switch edge i + 3 : toujours un autre pod
PAIRS = [(2 * i + 1, 2 * ((i + 3) % 8) + 2) for i in range(8)]
FLOWS = 4
SEEDS = (2026, 2027, 2028)
LOW, HIGH, RAMP, END = 1.0, 3.0, 4, 30
CUTS = 3
CUT_MBPS = 4
summary = {}


def profile(i):
    """Debit d'un flux de l'hote i : montee en 4 s, decalee de 1 s par hote."""
    start = 6 + i
    return [(0, LOW), (start, LOW), (start + RAMP, HIGH), (END, HIGH)]


def source_ports(seed):
    """Ports source de chaque hote, tires au hasard comme par un systeme reel.

    Les graines sont fixes : les 4 strategies recoivent les memes flux.
    """
    rng = random.Random(seed)
    return [rng.sample(range(32768, 60999), FLOWS) for _ in PAIRS]


def text(points):
    return ','.join('%g:%g' % p for p in points)


def result(process, timeout):
    return json.loads(process.communicate(timeout=timeout)[0].decode())


def measure_traffic(net, seed):
    """Paquets envoyes et recus, somme des delais et delai maximal, en ms."""
    pairs = [(net.get('h%d' % a), net.get('h%d' % b)) for a, b in PAIRS]
    sinks = [b.popen(['python3', TOOL, 'receive', str(END + 4)], stdout=subprocess.PIPE) for _, b in pairs]
    time.sleep(1)
    ports = source_ports(seed)
    sources = [a.popen(['python3', TOOL, 'profile', b.IP(), text(profile(i))] + [str(p) for p in ports[i]],
                       stdout=subprocess.PIPE) for i, (a, b) in enumerate(pairs)]
    sent = FLOWS * sum(sum(result(s, END + 30).values()) for s in sources)
    cells = [cell for s in sinks for flow in result(s, 30).values() for cell in flow.values()]
    received = sum(n for n, _ in cells)
    return sent, received, sum(n * d for n, d in cells), max(d for _, d in cells)


def measure_recovery(net):
    """Duree de la coupure en ms, pour chaque lien coupe."""
    from test_failures import active_path, wait_topology
    h1, h16 = net.get('h1', 'h16')
    loss(h1, h16.IP(), 2)
    cuts = []
    for i in range(CUTS):
        sink = h16.popen(['python3', TOOL, 'receive', '7'], stdout=subprocess.PIPE)
        time.sleep(0.5)
        source = h1.popen(['python3', TOOL, 'send', h16.IP(), '5', str(CUT_MBPS), str(25000 + i)],
                          stdout=subprocess.PIPE)
        time.sleep(2)
        agg, core = active_path(net)[1:3]
        net.configLinkStatus(agg.name, core.name, 'down')
        sent = sum(result(source, 20).values())
        received = sum(n for flow in result(sink, 20).values() for n, _ in flow.values())
        cuts.append(1000 * (sent - received) / traffic.packets_per_second(CUT_MBPS))
        print('   Lien %s - %s coupe : %.0f ms' % (agg, core, cuts[-1]))
        net.configLinkStatus(agg.name, core.name, 'up')
        check('Lien %s - %s retabli' % (agg, core), wait_topology(20, 32))
    return cuts


def runner(name):
    def run(net):
        from topology.link_capacity import limit_links
        print('\n== %s ==' % name)
        limit_links(net, CAPACITY)
        for a, b in PAIRS:
            loss(net.get('h%d' % a), net.get('h%d' % b).IP(), 2)
        rounds = []
        for seed in SEEDS:
            rounds.append(measure_traffic(net, seed))
            print('   Tirage %d : pertes %.2f %%' % (
                seed, 100 * (1 - rounds[-1][1] / rounds[-1][0])), flush=True)
        packets, arrived, delays, worst = zip(*rounds)
        to_mbps = traffic.FRAME * 8 / 1e6 / END / len(SEEDS)
        sent, received = sum(packets) * to_mbps, sum(arrived) * to_mbps
        lost = 100 * (1 - sum(arrived) / sum(packets))
        mean, worst = sum(delays) / sum(arrived), max(worst)
        log = log_text()
        check('%s : aucun lien declare en panne' % name, '[LINK DOWN]' not in log)
        moves = log.count('[REROUTE]')
        print('   Envoye %.1f Mb/s, recu %.1f Mb/s, pertes %.2f %%, delai %.1f ms, %d deplacement(s)'
              % (sent, received, lost, mean, moves))
        cuts = measure_recovery(net)
        summary[name] = sent, received, lost, mean, worst, moves, cuts
    return run


def main():
    if not os.path.exists(os.path.join(base.REPO, 'prediction', 'model.json')):
        sys.exit('Modele absent : lancer prediction/collect.py puis prediction/train.py')
    for name, env in STRATEGIES:
        base.main(tests=runner(name), env=dict(env, SDN_LINK_CAPACITY=CAPACITY))
        if name not in summary:
            return 1
        time.sleep(2)

    print('\n===== COMPARAISON FINALE =====')
    print('%-18s %8s %8s %8s %11s %11s %7s %14s' % (
        '', 'Envoye', 'Recu', 'Pertes', 'Delai moy.', 'Delai max.', 'Depl.', 'Reprise moy.'))
    for name, (sent, received, lost, mean, worst, moves, cuts) in summary.items():
        print('%-18s %8.1f %8.1f %6.2f %% %8.1f ms %8.1f ms %7d %11.0f ms' % (
            name, sent, received, lost, mean, worst, moves, sum(cuts) / len(cuts)))
    print('Debits en Mb/s, somme des 8 hotes, moyenne de %d tirages. Reprise : moyenne de %d coupures.\n'
          % (len(SEEDS), CUTS))

    lost = {name: values[2] for name, values in summary.items()}
    check('ECMP : moins de pertes que le chemin unique', lost['ECMP'] < lost['Chemin unique'])
    check('Reactif : moins de pertes que l\'ECMP seul', lost['ECMP + reactif'] < lost['ECMP'])
    check('Predictif : moins de pertes que l\'ECMP seul', lost['ECMP + predictif'] < lost['ECMP'])
    print('Reussis : %d/%d' % (sum(ok for _, ok in base.results), len(base.results)))
    return 0 if all(ok for _, ok in base.results) else 1


if __name__ == '__main__':
    sys.exit(main())
