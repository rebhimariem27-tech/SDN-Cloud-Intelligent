#!/usr/bin/env python3
"""Test de l'application web : deploiement, repartition et panne d'un replica.

Deux replicas Docker sont places dans des pods differents, derriere Nginx dans
h16. Pendant que h2 envoie des requetes, l'application de web1 est figee : son
conteneur tourne toujours, mais le service ne repond plus.

Usage : python3 tests/test_cloud.py [--python CHEMIN]   (dans le conteneur lab)
"""
import json
import os
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.abspath(__file__)
URL = 'http://10.0.0.16:8088/info'


def client(seconds):
    """Une requete toutes les 0,2 s ; affiche [instant, replica, duree]."""
    import urllib.request
    end, answers = time.time() + seconds, []
    while time.time() < end:
        start = time.time()
        try:
            with urllib.request.urlopen(URL, timeout=10) as answer:
                name = answer.headers['X-Replica']
        except OSError:
            name = None
        answers.append([start, name, time.time() - start])
        time.sleep(0.2)
    print(json.dumps(answers))


if len(sys.argv) == 3 and sys.argv[1] == 'client':
    client(float(sys.argv[2]))
    sys.exit()

import test_arp as base
from test_arp import check, log_text

sys.path[:0] = [os.path.join(base.REPO, 'topology')]
cloud = {}


def network():
    import fat_tree_cloud
    net, cloud['orchestrator'] = fat_tree_cloud.create_network()
    return net


def published():
    """Replicas presents dans le registre."""
    with open(os.path.join(base.REPO, 'cloud', 'registry.json')) as file:
        services = json.load(file)['services']
    return sorted(services['sdn-cloud-web']['instances'])


def wait_published(names, timeout=40):
    """Attend cet etat du registre ; renvoie le temps ecoule, ou None."""
    start = time.time()
    while time.time() - start < timeout:
        if published() == names:
            return time.time() - start
        time.sleep(0.2)
    return None


def ask(net, seconds):
    return net.get('h2').popen(['python3', HERE, 'client', str(seconds)], stdout=subprocess.PIPE)


def answers(process):
    return json.loads(process.communicate(timeout=90)[0].decode())


def shares(found):
    count = {}
    for _, name, _ in found:
        count[name] = count.get(name, 0) + 1
    return count


def run_tests(net):
    import fat_tree_cloud
    orchestrator = cloud['orchestrator']
    balancer = None
    try:
        print('\n== Deploiement ==')
        orchestrator.configure_replicas()
        orchestrator.start_monitoring()
        check('1. Deux replicas publies', wait_published(['web1', 'web2']) is not None, str(published()))
        balancer = fat_tree_cloud.start_balancer(net)
        time.sleep(4)

        print('\n== Repartition ==')
        found = answers(ask(net, 8))
        count = shares(found)
        check('2. Toutes les requetes aboutissent', None not in count, '%d requetes' % len(found))
        check('2. Les deux replicas repondent', {'web-1', 'web-2'} <= set(count), str(count))
        mac = '00:00:00:00:01:02'
        paths = [line for line in log_text().splitlines() if '[SELECTED PATH]' in line and mac in line]
        check('2. Le trafic de web2 passe par le coeur', any(line.count('switch:') == 5 for line in paths))

        print('\n== Terminal de h1 occupe ==')
        h1 = net.get('h1')
        h1.sendCmd('sleep 12')
        time.sleep(11)
        check('3. Aucun replica retire a tort', published() == ['web1', 'web2'], str(published()))
        h1.waitOutput()

        print('\n== Application de web1 figee ==')
        pid = int(subprocess.check_output(['docker', 'inspect', '-f', '{{.State.Pid}}', 'mn.web1']))
        process = ask(net, 30)
        time.sleep(5)
        frozen = time.time()
        os.kill(pid, signal.SIGSTOP)
        delay = wait_published(['web2'])
        running = subprocess.check_output(['docker', 'inspect', '-f', '{{.State.Running}}', 'mn.web1']).decode().strip()
        check('4. Le conteneur tourne toujours', running == 'true')
        check('4. web1 retire du registre', delay is not None, 'apres %.1f s' % (delay or 0))
        found = answers(process)
        lost = [a for a in found if a[1] is None]
        check('4. Aucune requete perdue', not lost, '%d sur %d' % (len(lost), len(found)))
        after = [a for a in found if a[0] > frozen + (delay or 0) + 6]
        check('4. Seul web2 repond ensuite', set(shares(after)) == {'web-2'}, str(shares(after)))
        print('   Requete la plus lente : %.1f s pendant la panne, %.0f ms ensuite' % (
            max(a[2] for a in found), 1000 * max(a[2] for a in after)))

        print('\n== Retour de web1 ==')
        os.kill(pid, signal.SIGCONT)
        delay = wait_published(['web1', 'web2'])
        check('5. web1 publie a nouveau', delay is not None, 'apres %.1f s' % (delay or 0))
        time.sleep(4)
        count = shares(answers(ask(net, 8)))
        check('5. Les deux replicas repondent', {'web-1', 'web-2'} <= set(count) and None not in count, str(count))
    finally:
        fat_tree_cloud.stop_balancer(balancer)
        orchestrator.stop_monitoring()


if __name__ == '__main__':
    sys.exit(base.main(tests=run_tests, network=network))
