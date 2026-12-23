#!/usr/bin/env python3
"""Test de l'ECMP dans Mininet : repartition des flux sur les switches core.

Usage : sudo python3 tests/test_ecmp.py [--python CHEMIN]
"""
import os
import re
import subprocess
import sys
import time

sys.dont_write_bytecode = True

import test_arp as base
import test_telemetry as telemetry
from test_arp import check, log_text, loss
from test_failures import wait_topology

SENDER = os.path.abspath(telemetry.__file__)
MBPS = 8
SECONDS = 12


def core_rates(net, ports, flows):
    """Envoie des flux de h1 vers h16 ; renvoie (envoye, recu, debit par core)."""
    h1, h16 = net.get('h1', 'h16')
    sink = h16.popen(['python3', SENDER, 'receive'])
    time.sleep(1)
    source = h1.popen(['python3', SENDER, 'send', h16.IP(), str(MBPS), str(SECONDS), str(flows)],
                      stdout=subprocess.PIPE)
    begin = time.time()
    sent = float(source.communicate(timeout=SECONDS + 15)[0].decode())
    sink.kill()
    time.sleep(2)

    def stamp(t):
        return time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(t))
    window = [r for r in telemetry.rows(ports)
              if stamp(begin + 3) <= r['time'] < stamp(begin + SECONDS - 1)]

    def rate(switch, peer, field):
        return telemetry.mean([float(r[field]) for r in window
                               if r['switch'] == switch and r['peer'] == peer])
    cores = {c: rate(c, agg, 'rx_mbps') for c, agg in
             (('c1', 'a1_1'), ('c2', 'a1_1'), ('c3', 'a1_2'), ('c4', 'a1_2'))}
    return sent, rate('e4_2', h16.IP(), 'tx_mbps'), cores


def show(cores):
    return ' '.join('%s=%.2f' % item for item in cores.items())


def used(cores):
    return [c for c, mbps in cores.items() if mbps > 0.1]


def run_tests(net):
    h1, h16 = net.get('h1', 'h16')
    print('\n== Tests ==')
    run = re.search(r'\[TELEMETRY\] Writing to (.*)', log_text()).group(1).strip()
    ports = os.path.join(run, 'ports.csv')
    lost = net.pingAll()
    check('pingall', lost == 0, '%.0f%% de perte' % lost)

    print('\n-- Un seul flux --')
    sent, got, cores = core_rates(net, ports, 1)
    check('1. Un flux garde un seul chemin', len(used(cores)) == 1, show(cores))

    print('\n-- 32 flux --')
    sent, got, cores = core_rates(net, ports, 32)
    check('2. Les 4 switches core sont utilises', len(used(cores)) == 4, show(cores))
    check('2. Tout le trafic arrive', telemetry.close(got, sent), '%.2f sur %.2f Mb/s' % (got, sent))

    print('\n-- 32 flux, lien a1_1 - c1 coupe --')
    net.configLinkStatus('a1_1', 'c1', 'down')
    check('3. Lien retire', wait_topology(20, 31))
    sent, got, cores = core_rates(net, ports, 32)
    check('3. Repartition sur les 3 autres', used(cores) == ['c2', 'c3', 'c4'], show(cores))
    check('3. Tout le trafic arrive', telemetry.close(got, sent), '%.2f sur %.2f Mb/s' % (got, sent))
    net.configLinkStatus('a1_1', 'c1', 'up')
    check('3. Lien retabli', wait_topology(20, 32))

    print('\n-- TCP et paquets fragmentes --')
    server = h16.popen(['python3', '-m', 'http.server', '8000', '--directory', base.REPO])
    time.sleep(2)
    out = h1.cmd('for i in 1 2 3 4 5 6 7 8; do python3 -c "import urllib.request as u; '
                 'print(u.urlopen(\'http://%s:8000/README.md\', timeout=5).status)"; done' % h16.IP())
    server.kill()
    check('4. 8 connexions TCP', out.count('200') == 8, '%d reussies' % out.count('200'))
    out = h1.cmd('ping -c 3 -i 0.5 -W 2 -s 4000 %s' % h16.IP())
    check('4. Ping fragmente (4000 octets)', ' 0% packet loss' in out)


if __name__ == '__main__':
    sys.exit(base.main(tests=run_tests))
