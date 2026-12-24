#!/usr/bin/env python3
"""Enregistre du trafic varie dans Mininet, pour entrainer le modele.

Les 16 hotes envoient en meme temps vers un autre pod. Leur debit change au
hasard : montees, descentes, paliers et sauts. Le controleur mesure tous les
liens, sans deplacer de flux.

Usage : sudo python3 prediction/collect.py [--python CHEMIN]
Resultat : data/training/ports.csv
"""
import os
import random
import shutil
import subprocess
import sys
import time

sys.dont_write_bytecode = True
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [REPO, os.path.join(REPO, 'tests')]

import test_arp as base
import traffic

CAPACITY = 10
SECONDS = 150
MAX_MBPS = 5
OUTPUT = os.path.join(REPO, 'data', 'training')


def random_profile(rng, seconds=SECONDS):
    """[(instant, debit)] : suite de montees, paliers et sauts."""
    points = [(0.0, rng.uniform(0, MAX_MBPS / 2))]
    while points[-1][0] < seconds:
        moment, rate = points[-1]
        kind = rng.choice(('rampe', 'rampe', 'palier', 'saut'))
        if kind == 'palier':
            points.append((moment + rng.uniform(3, 10), rate))
        else:
            length = rng.uniform(4, 15) if kind == 'rampe' else 0.1
            points.append((moment + length, rng.uniform(0, MAX_MBPS)))
    return points


def record(net):
    from topology.link_capacity import limit_links
    limit_links(net, CAPACITY)
    rng = random.Random(2026)
    hosts = net.hosts
    tool = os.path.abspath(traffic.__file__)
    # Decouverte des hotes
    for i, host in enumerate(hosts):
        base.loss(host, hosts[(i + 4) % 16].IP())
    print('Enregistrement pendant %d s...' % SECONDS, flush=True)
    quiet = {'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
    jobs = [h.popen(['python3', tool, 'receive', str(SECONDS + 5)], **quiet) for h in hosts]
    for i, host in enumerate(hosts):
        target = hosts[(i + 4 * rng.randint(1, 3)) % 16]
        points = ','.join('%.2f:%.2f' % p for p in random_profile(rng))
        jobs.append(host.popen(['python3', tool, 'profile', target.IP(), points,
                                str(22000 + 2 * i), str(22001 + 2 * i)], **quiet))
    time.sleep(SECONDS)
    for job in jobs:
        if job.poll() is None:
            job.terminate()
    time.sleep(1.5)
    os.makedirs(OUTPUT, exist_ok=True)
    copy = os.path.join(OUTPUT, 'ports.csv')
    shutil.copyfile(os.path.join(REPO, 'data', 'telemetry', 'latest', 'ports.csv'), copy)
    # Le script tourne avec sudo : rendre les fichiers a l'utilisateur
    if 'SUDO_UID' in os.environ:
        for path in (OUTPUT, copy):
            os.chown(path, int(os.environ['SUDO_UID']), int(os.environ['SUDO_GID']))
    with open(copy) as file:
        base.check('Mesures enregistrees', sum(1 for _ in file) > SECONDS * 64, copy)


if __name__ == '__main__':
    sys.exit(base.main(tests=record, env={
        'SDN_LINK_CAPACITY': CAPACITY, 'SDN_REROUTE': 0, 'SDN_PREDICT': 0}))
