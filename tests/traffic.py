#!/usr/bin/env python3
"""Generateur de trafic UDP qui mesure les pertes et le delai.

  traffic.py receive SECONDES
  traffic.py send IP SECONDES MBPS PORT_SOURCE [PORT_SOURCE ...]

Chaque port source est un flux de MBPS. Le recepteur affiche en JSON, par
flux et par seconde, le nombre de paquets recus et leur delai moyen en ms.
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


def send(ip, seconds, mbps, ports):
    socks = []
    for port in ports:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(('', port))
        socks.append(sock)
    pps = packets_per_second(mbps)
    start, sent = time.time(), 0
    while time.time() - start < seconds:
        while sent < (time.time() - start) * pps:
            for sock in socks:
                stamp = struct.pack('!dd', start, time.time())
                sock.sendto(stamp.ljust(PAYLOAD, b'x'), (ip, PORT))
            sent += 1
        time.sleep(0.001)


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
    if sys.argv[1] == 'send':
        send(sys.argv[2], float(sys.argv[3]), float(sys.argv[4]), [int(p) for p in sys.argv[5:]])
    else:
        receive(float(sys.argv[2]))
