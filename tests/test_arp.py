#!/usr/bin/env python3
"""Test ARP de bout en bout dans Mininet.

Demarre le controleur et le reseau, lance les tests, puis arrete tout.

Usage : sudo python3 tests/test_arp.py [--python CHEMIN]

CHEMIN est le Python de l'environnement virtuel contenant os-ken
(par defaut : ~/sdn-env/bin/python).
"""
import argparse
import os
import pwd
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
HERE = os.path.abspath(__file__)
REPO = os.path.dirname(os.path.dirname(HERE))
LOG = None  # defini dans main()

# --- petits outils ARP, executes dans les hotes Mininet ---
def frame(mac, sip, tip):
    m = bytes.fromhex(mac.replace(':', ''))
    return (b'\xff' * 6 + m + struct.pack('!HHHBBH', 0x0806, 1, 0x0800, 6, 4, 1)
            + m + socket.inet_aton(sip) + b'\0' * 6 + socket.inet_aton(tip)).ljust(60, b'\0')

def helper(mode, iface, mac, ip):
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806))
    s.bind((iface, 0))
    if mode == 'announce':
        s.send(frame(mac, ip, ip)); return
    if mode == 'probe':
        s.send(frame(mac, '0.0.0.0', ip))
    want = 2 if mode == 'probe' else 1
    end = time.time() + 4
    while time.time() < end:
        s.settimeout(max(0.05, end - time.time()))
        try: d, addr = s.recvfrom(2048)
        except socket.timeout: break
        if addr[2] == socket.PACKET_OUTGOING: continue
        if struct.unpack('!H', d[20:22])[0] == want and d[28:32] == socket.inet_aton(ip):
            print('RECU'); return
    print('RIEN')

if len(sys.argv) == 6 and sys.argv[1] == 'helper':
    helper(*sys.argv[2:]); sys.exit()

CTRL = '''import logging, signal
from os_ken import cfg
from os_ken.base.app_manager import AppManager
from os_ken.controller import controller
signal.signal(signal.SIGINT, signal.SIG_DFL)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
cfg.CONF([], project="os_ken")
AppManager.run_apps(["controller.sdn_controller"])
'''
results = []
def check(name, ok, detail=''):
    results.append((name, ok))
    print('   %s  %s  %s' % ('OK   ' if ok else 'ECHEC', name, detail), flush=True)
def log_text(pos=0):
    with open(LOG, errors='replace') as f:
        f.seek(pos); return f.read()
def loss(host, ip, n=3):
    out = host.cmd('ping -c %d -i 0.5 -W 2 %s' % (n, ip))
    m = re.search(r'([\d.]+)% packet loss', out)
    return float(m.group(1)) if m else 100.0
def tool(host, mode, ip):
    return ['python3', HERE, 'helper', mode, str(host.defaultIntf()), host.MAC(), ip]

def run_tests(net):
    h = {n: net.get('h%d' % n) for n in range(1, 17)}
    print('\n== Tests ==')
    lost = net.pingAll()
    check('pingall', lost == 0, '%.0f%% de perte' % lost)

    h[9].cmd('ip addr flush dev h9-eth0')
    h[10].cmd('ip addr add 10.0.0.9/24 dev h10-eth0')
    h[16].cmd('ip neigh flush all')
    l = loss(h[16], '10.0.0.9', 5)
    check('1-2. IP reprise par un autre hote', l == 0, '%.0f%% de perte' % l)

    p = h[16].popen(tool(h[16], 'listen', '10.0.0.1'), stdout=subprocess.PIPE)
    time.sleep(1)
    h[1].cmd(' '.join(tool(h[1], 'announce', '10.0.0.1')))
    out = p.communicate(timeout=10)[0].decode()
    check('5. ARP gratuit de h1 recu par h16', 'RECU' in out)

    out = h[1].cmd(' '.join(tool(h[1], 'probe', '10.0.0.16')))
    check('6. Adresse en double detectee', 'RECU' in out)

    net.configLinkStatus('h3', 'e1_2', 'down'); time.sleep(1)
    pos = os.path.getsize(LOG)
    h[16].cmd('ip neigh flush all; ping -c 1 -W 1 10.0.0.3'); time.sleep(.5)
    arp = [x for x in log_text(pos).splitlines() if '[ARP ' in x]
    i = next((k for k, x in enumerate(arp) if '10.0.0.16 asks for 10.0.0.3' in x and x.endswith('10.0.0.3')), None)
    check('3. Port coupe : demande rediffusee',
          i is not None and i + 1 < len(arp) and '[ARP FLOOD]' in arp[i + 1])
    net.configLinkStatus('h3', 'e1_2', 'up'); time.sleep(2)
    l = loss(h[16], '10.0.0.3')
    check('3. h3 rebranche', l == 0, '%.0f%% de perte' % l)

    net.configLinkStatus('h3', 'e1_2', 'down')
    h[8].cmd('ip link set dev h8-eth0 address 00:00:00:00:00:03')
    h[8].cmd('ip addr flush dev h8-eth0; ip addr add 10.0.0.3/24 dev h8-eth0')
    l = loss(h[8], '10.0.0.16')
    check('4. Hote deplace (h8 prend la place de h3)', l == 0, '%.0f%% de perte' % l)

def main(tests=run_tests, env=None, network=None):
    """network: fonction qui cree un autre reseau que le Fat-Tree seul."""
    global LOG
    user = os.environ.get('SUDO_USER', 'root')
    default_python = os.path.join(pwd.getpwnam(user).pw_dir, 'sdn-env/bin/python')
    ap = argparse.ArgumentParser(description='Test du controleur dans Mininet (sudo requis).')
    ap.add_argument('--python', default=default_python,
                    help="Python contenant os-ken (defaut : %(default)s)")
    args = ap.parse_args()
    if os.geteuid() != 0:
        sys.exit('A lancer avec sudo.')
    if not os.access(args.python, os.X_OK):
        sys.exit('Python introuvable : %s (voir --python)' % args.python)
    busy = False
    for p in (6633, 6653):
        with socket.socket() as s:
            busy = busy or s.connect_ex(('127.0.0.1', p)) == 0
    bridges = subprocess.run(['ovs-vsctl', 'list-br'], capture_output=True, text=True).stdout.split()
    if busy or bridges:
        sys.exit('Un controleur ou un Mininet est encore actif.\n'
                 'Quittez Mininet (exit), arretez le controleur (Ctrl+C), '
                 'puis si besoin : sudo mn -c')
    sys.path.insert(0, REPO)
    from mininet.net import Mininet
    from mininet.node import OVSSwitch, RemoteController
    from topology.fat_tree import FatTreeTopo
    fd, LOG = tempfile.mkstemp(prefix='sdn-controller-', suffix='.log')
    os.close(fd)
    ctrl = net = None
    try:
        with open(LOG, 'w') as f:
            ctrl = subprocess.Popen(['sudo', '-u', user, 'env', *('%s=%s' % v for v in (env or {}).items()),
                                     args.python, '-B', '-c', CTRL], cwd=REPO,
                                    stdin=subprocess.DEVNULL, stdout=f, stderr=f, start_new_session=True)
        time.sleep(3)
        if ctrl.poll() is not None:
            sys.exit('Le controleur ne demarre pas :\n' + log_text())
        if network:
            net = network()
        else:
            net = Mininet(topo=FatTreeTopo(k=4), controller=None, switch=OVSSwitch, autoSetMacs=True)
            net.addController('c0', controller=RemoteController, ip='127.0.0.1', port=6633)
        net.start()
        print('\nAttente des 20 switches et 32 liens...', flush=True)
        end = time.time() + 90
        while 'Switches=20 | Inter-switch links=32' not in log_text():
            if time.time() > end:
                check('Topologie complete', False); return 1
            time.sleep(1)
        time.sleep(3)
        tests(net)
    finally:
        print('\nArret...', flush=True)
        if net: net.stop()
        if ctrl and ctrl.poll() is None:
            os.killpg(ctrl.pid, signal.SIGKILL)
        if results:
            print('\n===== RESULTAT =====')
            for n, ok in results: print('%s  %s' % ('OK   ' if ok else 'ECHEC', n))
            print('Reussis : %d/%d' % (sum(ok for _, ok in results), len(results)))
        print('Journal du controleur :', LOG)
    return 0 if results and all(ok for _, ok in results) else 1

if __name__ == '__main__':
    sys.exit(main())
