#!/usr/bin/env python3
"""Test de la telemetrie dans Mininet.

Envoie un trafic UDP de debit connu de h1 vers h16, puis compare ce debit
avec celui mesure par le controleur.

Usage : sudo python3 tests/test_telemetry.py [--python CHEMIN]
"""
import csv
import json
import os
import re
import socket
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.abspath(__file__)
PORT = 5005
FIRST_SOURCE_PORT = 20000
PAYLOAD = 1000
FRAME = PAYLOAD + 42  # Ethernet 14 + IPv4 20 + UDP 8


def send(ip, mbps, seconds, flows=1):
    """Envoie a debit constant, puis affiche le debit reellement envoye.

    Le debit total est partage entre plusieurs flux, un par port source.
    """
    socks = []
    for i in range(flows):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(('', FIRST_SOURCE_PORT + i))
        socks.append(sock)
    pps = mbps * 1e6 / (FRAME * 8)
    start, sent = time.time(), 0
    while time.time() - start < seconds:
        while sent < (time.time() - start) * pps:
            socks[sent % flows].sendto(b'x' * PAYLOAD, (ip, PORT))
            sent += 1
        time.sleep(0.002)
    print(sent * FRAME * 8 / (time.time() - start) / 1e6)


def receive():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(('', PORT))
    while True:
        sock.recv(2048)


if len(sys.argv) > 1 and sys.argv[1] == 'send':
    send(sys.argv[2], float(sys.argv[3]), float(sys.argv[4]), *map(int, sys.argv[5:6]))
    sys.exit()
if len(sys.argv) > 1 and sys.argv[1] == 'receive':
    receive()

import test_arp as base
from test_arp import check, log_text, loss

MBPS = 8
SECONDS = 15


def rows(path):
    with open(path, newline='') as f:
        return list(csv.DictReader(f))


def mean(values):
    return sum(values) / len(values) if values else 0.0


def close(measured, expected):
    return abs(measured - expected) <= 0.1 * expected


def run_tests(net):
    h1, h16 = net.get('h1', 'h16')
    print('\n== Tests ==')
    found = re.search(r'\[TELEMETRY\] Writing to (.*)', log_text())
    check('Telemetrie demarree', bool(found))
    if not found:
        return
    run = found.group(1).strip()
    ports, events = os.path.join(run, 'ports.csv'), os.path.join(run, 'events.csv')
    loss(h1, h16.IP())
    loss(h16, h1.IP())

    print('   Trafic : %d Mb/s de h1 vers h16 pendant %d s' % (MBPS, SECONDS))
    sink = h16.popen(['python3', HERE, 'receive'])
    time.sleep(1)
    source = h1.popen(['python3', HERE, 'send', h16.IP(), str(MBPS), str(SECONDS)],
                      stdout=subprocess.PIPE)
    begin = time.time()
    out = source.communicate(timeout=SECONDS + 15)[0].decode()
    sink.kill()
    sent = float(out)
    time.sleep(2)

    # On ignore le debut et la fin du trafic.
    def stamp(t):
        return time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(t))
    window = [r for r in rows(ports) if stamp(begin + 3) <= r['time'] < stamp(begin + SECONDS - 2)]
    seconds = SECONDS - 5
    print('   Debit reellement envoye : %.2f Mb/s' % sent)

    source_rows = [r for r in window if r['switch'] == 'e1_1' and r['peer'] == h1.IP()]
    rate = mean([float(r['rx_mbps']) for r in source_rows])
    check('Une mesure par seconde', abs(len(source_rows) - seconds) <= 2,
          '%d mesures en %d s' % (len(source_rows), seconds))
    check('Debit a l\'entree (h1 -> e1_1)', close(rate, sent), '%.2f Mb/s mesures' % rate)
    rate = mean([float(r['tx_mbps']) for r in window if r['switch'] == 'e4_2' and r['peer'] == h16.IP()])
    check('Debit a la sortie (e4_2 -> h16)', close(rate, sent), '%.2f Mb/s mesures' % rate)
    cores = {c: mean([float(r['rx_mbps']) for r in window if r['switch'] == c and r['peer'] == 'a1_1'
                      or r['switch'] == c and r['peer'] == 'a1_2']) for c in ('c1', 'c2', 'c3', 'c4')}
    check('Debit dans les switches core', close(sum(cores.values()), sent),
          ' '.join('%s=%.2f' % c for c in cores.items()))
    idle = mean([float(r['rx_mbps']) for r in window if r['switch'] == 'e2_1'])
    check('Pas de trafic ailleurs (e2_1)', idle < 0.1, '%.3f Mb/s' % idle)

    net.configLinkStatus('e1_1', 'a1_1', 'down')
    time.sleep(3)
    kinds = [(r['type'], r['detail']) for r in rows(events)]
    check('Panne enregistree', any(k == 'LINK_DOWN' and 'e1_1' in d and 'a1_1' in d for k, d in kinds))
    with open(os.path.join(os.path.dirname(run), 'state.json')) as f:
        state = json.load(f)
    check('Etat a jour (state.json)', (state['switches'], state['links_up']) == (20, 31),
          '%(switches)d switches, %(links_up)d liens' % state)
    net.configLinkStatus('e1_1', 'a1_1', 'up')
    time.sleep(5)
    kinds = [(r['type'], r['detail']) for r in rows(events)]
    last = [k for k, d in kinds if 'e1_1' in d and 'a1_1' in d][-1:]
    check('Retour enregistre', last == ['LINK_UP'])
    print('\nMesures :', run)


if __name__ == '__main__':
    sys.exit(base.main(tests=run_tests))
