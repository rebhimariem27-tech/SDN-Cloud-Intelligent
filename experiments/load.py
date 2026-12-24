#!/usr/bin/env python3
"""Measuring clients and servers of the campaign, run inside the hosts.

  load.py serve SECONDS                  receives the file transfers
  load.py transfers IP SECONDS SEED      sends one file per second
  load.py http IP PORT SECONDS SEED      one web request every 0.2 s
  load.py listen SECONDS                 receives the probe
  load.py probe IP SECONDS PORT          one small packet every 5 ms

The source ports come from the seed, because ECMP places a flow by its ports:
every strategy receives the same flows. Results are printed in JSON.
"""
import http.client
import json
import random
import socket
import struct
import sys
import threading
import time

TRANSFER_PORT, PROBE_PORT = 5008, 5007
FILE_BYTES = 250_000
PROBE_PERIOD = 0.005


def ports(seed, name):
    rng = random.Random('%s-%s' % (seed, name))
    return iter(rng.sample(range(32768, 60999), 2000))


def serve(seconds):
    def answer(connection):
        with connection:
            while connection.recv(65536):
                pass
            connection.sendall(b'k')

    server = socket.create_server(('', TRANSFER_PORT), backlog=64)
    server.settimeout(0.5)
    end = time.time() + seconds
    while time.time() < end:
        try:
            threading.Thread(target=answer, args=(server.accept()[0],), daemon=True).start()
        except socket.timeout:
            pass


def transfers(ip, seconds, seed):
    """[start, duration in ms or null] of each file, received entirely."""
    begin, results, sources = time.time(), [], ports(seed, 'transfers')
    payload = bytes(FILE_BYTES)
    while time.time() - begin < seconds:
        start = time.time()
        try:
            with socket.create_connection((ip, TRANSFER_PORT), 15, ('', next(sources))) as sock:
                sock.sendall(payload)
                sock.shutdown(socket.SHUT_WR)
                done = sock.recv(1) == b'k'
        except OSError:
            done = False
        now = time.time()
        results.append([round(start - begin, 3), round(1000 * (now - start), 1) if done else None])
        time.sleep(max(0, 1 - (now - start)))
    print(json.dumps(results))


def web(ip, port, seconds, seed):
    """[start, duration in ms or null, replica] of each request."""
    begin, results, sources = time.time(), [], ports(seed, 'http')
    while time.time() - begin < seconds:
        start, replica = time.time(), None
        client = http.client.HTTPConnection(ip, port, timeout=10, source_address=('', next(sources)))
        try:
            client.request('GET', '/info')
            answer = client.getresponse()
            answer.read()
            replica = answer.headers['X-Replica'] if answer.status == 200 else None
        except (OSError, http.client.HTTPException):
            pass
        client.close()
        now = time.time()
        results.append([round(start - begin, 3), round(1000 * (now - start), 1) if replica else None, replica])
        time.sleep(0.2)
    print(json.dumps(results))


def listen(seconds):
    """Longest silences of the probe: [clock time of the start, length in ms]."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(('', PROBE_PORT))
    sock.settimeout(0.5)
    end, last, gaps, count = time.time() + seconds, None, [], 0
    while time.time() < end:
        try:
            stamp, = struct.unpack('!d', sock.recv(64))
        except socket.timeout:
            continue
        # Sending times: the queueing delay does not count as a silence
        if last and stamp - last > 3 * PROBE_PERIOD:
            gaps.append([last, round(1000 * (stamp - last), 1)])
        last, count = max(stamp, last or 0), count + 1
    print(json.dumps({'received': count, 'gaps': gaps}))


def probe(ip, seconds, port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(('', port))
    begin, sent = time.time(), 0
    while time.time() - begin < seconds:
        sock.sendto(struct.pack('!d', time.time()), (ip, PROBE_PORT))
        sent += 1
        time.sleep(max(0, begin + sent * PROBE_PERIOD - time.time()))
    print(json.dumps(sent))


if __name__ == '__main__':
    mode, args = sys.argv[1], sys.argv[2:]
    if mode == 'serve':
        serve(float(args[0]))
    elif mode == 'transfers':
        transfers(args[0], float(args[1]), args[2])
    elif mode == 'http':
        web(args[0], int(args[1]), float(args[2]), args[3])
    elif mode == 'listen':
        listen(float(args[0]))
    elif mode == 'probe':
        probe(args[0], float(args[1]), int(args[2]))
