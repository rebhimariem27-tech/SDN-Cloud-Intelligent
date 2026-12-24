#!/usr/bin/env python3
"""Generateur de trafic UDP qui mesure les pertes et le delai.

  traffic.py receive SECONDES
  traffic.py send IP SECONDES MBPS PORT_SOURCE [PORT_SOURCE ...]
  traffic.py profile IP POINTS PORT_SOURCE [PORT_SOURCE ...]

--dscp N, a la fin, marque les paquets (46 : trafic prioritaire).
Chaque port source est un flux. POINTS donne son debit dans le temps, par
exemple 0:2,8:2,16:6.5 : 2 Mb/s pendant 8 s, puis une montee jusqu'a 6,5.
Le recepteur affiche en JSON, par flux et par seconde, le nombre de paquets
recus et leur delai moyen en ms. L'emetteur affiche le nombre de paquets
envoyes par flux et par seconde.
Les hotes Mininet partagent la meme horloge, donc le delai est exact.
"""
import json
import socket
import struct
import sys
import time

PORT = 5006
PAYLOAD = 1000
FRAME = PAYLOAD + 42


def packets_per_second(mbps):
    return mbps * 1e6 / (FRAME * 8)


def rate_at(points, moment):
    """Debit en Mb/s a un instant, par interpolation lineaire."""
    for (t0, r0), (t1, r1) in zip(points, points[1:]):
        if moment < t1:
            return r0 + (r1 - r0) * (moment - t0) / (t1 - t0)
    return points[-1][1]


def send(ip, points, ports, dscp=0):
    socks = []
    for port in ports:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, dscp << 2)
        sock.bind(('', port))
        socks.append(sock)
    start = last = time.time()
    due, sent = 0.0, {}
    while True:
        now = time.time()
        if now - start >= points[-1][0]:
            break
        due += packets_per_second(rate_at(points, now - start)) * (now - last)
        last = now
        while due >= 1:
            stamp = time.time()
            for sock in socks:
                sock.sendto(struct.pack('!dd', start, stamp).ljust(PAYLOAD, b'x'), (ip, PORT))
            second = int(stamp - start)
            sent[second] = sent.get(second, 0) + 1
            due -= 1
        time.sleep(0.001)
    print(json.dumps(sent))


def receive(seconds):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    sock.bind(('', PORT))
    sock.settimeout(0.5)
    end, flows = time.time() + seconds, {}
    while time.time() < end:
        try:
            data, address = sock.recvfrom(2048)
        except socket.timeout:
            continue
        start, stamp = struct.unpack_from('!dd', data)
        cell = flows.setdefault(address[1], {}).setdefault(int(stamp - start), [0, 0.0])
        cell[0] += 1
        cell[1] += (time.time() - stamp) * 1000
    print(json.dumps({port: {second: [n, total / n] for second, (n, total) in cells.items()}
                      for port, cells in flows.items()}))


if __name__ == '__main__':
    mark = 0
    if '--dscp' in sys.argv:
        position = sys.argv.index('--dscp')
        mark = int(sys.argv[position + 1])
        del sys.argv[position:position + 2]
    if sys.argv[1] == 'send':
        rate = float(sys.argv[4])
        send(sys.argv[2], [(0, rate), (float(sys.argv[3]), rate)], [int(p) for p in sys.argv[5:]], mark)
    elif sys.argv[1] == 'profile':
        send(sys.argv[2], [tuple(map(float, p.split(':'))) for p in sys.argv[3].split(',')],
             [int(p) for p in sys.argv[4:]], mark)
    else:
        receive(float(sys.argv[2]))
