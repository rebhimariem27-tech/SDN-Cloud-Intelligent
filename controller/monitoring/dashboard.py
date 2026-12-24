#!/usr/bin/env python3
"""Tableau de bord du reseau dans le terminal.

Lit data/telemetry/state.json, que le controleur met a jour chaque
seconde. N'a besoin ni de sudo, ni d'os-ken.

Usage : python3 controller/monitoring/dashboard.py [--once] [--links N]
"""
import argparse
import json
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DIRECTORY = os.environ.get('SDN_TELEMETRY_DIR', os.path.join(ROOT, 'data', 'telemetry'))

# Sans nouvelle donnee depuis ce delai, le controleur est considere arrete
STALE = 4.0

# En dessous, un lien ne porte que les messages LLDP
MIN_MBPS = 0.05

COLORS = {'red': '31', 'green': '32', 'yellow': '33', 'cyan': '36', 'bold': '1', 'dim': '2'}

EVENTS = {
    'LINK_DOWN': ('LIEN COUPÉ', 'red'),
    'LINK_UP': ('LIEN ACTIF', 'green'),
    'SWITCH_DOWN': ('SWITCH ARRÊTÉ', 'red'),
    'SWITCH_UP': ('SWITCH ACTIF', 'green'),
    'RECOVERY': ('REPRISE', 'cyan'),
    'CONGESTION': ('CONGESTION', 'yellow'),
    'CONGESTION_END': ('LIEN LIBÉRÉ', 'green'),
    'PREDICTION': ('PRÉVISION', 'yellow'),
    'LSP': ('CHEMIN MPLS', 'cyan'),
    'REROUTE': ('REROUTAGE', 'cyan'),
    'VERIFIED': ('EFFET VÉRIFIÉ', 'green'),
    'NO_EFFECT': ('SANS EFFET', 'yellow'),
    'PREDICTION_OFF': ('PRÉVISION OFF', 'yellow'),
    'PREDICTION_ON': ('PRÉVISION ON', 'green'),
    'SATURATION': ('SATURATION', 'red'),
}


def expected_links():
    """Les 32 liens entre switches du Fat-Tree k=4."""
    links = set()
    for pod in range(1, 5):
        for i in (1, 2):
            agg = 'a%d_%d' % (pod, i)
            links.update(frozenset((agg, 'c%d' % c)) for c in (2 * i - 1, 2 * i))
            links.update(frozenset((agg, 'e%d_%d' % (pod, j))) for j in (1, 2))
    return links


def missing_elements(state):
    """Noms des switches sans aucun lien, puis des autres liens absents."""
    expected = expected_links()
    missing = expected - {frozenset((l['a'], l['b'])) for l in state['links']}
    names = sorted({name for link in expected for name in link})
    isolated = [n for n in names if all(l in missing for l in expected if n in l)]
    links = [' - '.join(sorted(l)) for l in missing if not l & set(isolated)]
    return isolated, sorted(links)


def directions(state):
    """[(debit, 'de -> vers')] pour chaque sens de chaque lien."""
    flows = []
    for link in state['links']:
        flows.append((link['a_to_b_mbps'] or 0, link['a'], link['b']))
        flows.append((link['b_to_a_mbps'] or 0, link['b'], link['a']))
    return sorted(flows, key=lambda f: (-f[0], f[1], f[2]))


def bar(value, maximum, size=20):
    # Sans trafic, les seuls messages LLDP ne doivent pas remplir la barre.
    full = min(size, round(size * value / maximum)) if value >= MIN_MBPS else 0
    return '█' * full + '░' * (size - full)


def build(state, age, max_links):
    """Liste de lignes ; une ligne est une liste de (texte, couleur)."""
    lines = []

    def add(*parts):
        lines.append([p if isinstance(p, tuple) else (p, None) for p in parts])

    def title(text):
        add()
        add((' ' + text, 'bold'))

    complete = (state['switches'] == state['expected_switches']
                and state['links_up'] == state['expected_links'])
    if age > STALE:
        status = ('CONTRÔLEUR ARRÊTÉ (dernière mesure il y a %d s)' % age, 'red')
    elif not state['links_up']:
        status = ('EN ATTENTE DU RÉSEAU', 'yellow')
    elif complete:
        status = ('RÉSEAU COMPLET', 'green')
    else:
        status = ('RÉSEAU DÉGRADÉ', 'red')

    add((' SDN MONITOR', 'bold'), '   %s   ' % state['time'][11:19], status)
    add(' Switches %d/%d    Liens %d/%d    Hôtes %d' % (
        state['switches'], state['expected_switches'],
        state['links_up'], state['expected_links'], len(state['hosts'])))

    if state['links_up'] and not complete:
        switches, links = missing_elements(state)
        if switches:
            add((' Switches isolés : ' + ', '.join(switches), 'red'))
        if links:
            add((' Liens absents : ' + ', '.join(links), 'red'))

    capacity = state.get('capacity_mbps')
    if capacity:
        add(' Capacité des liens %g Mb/s    Reroutage %s    Prédiction %s' % (
            capacity, 'actif' if state.get('rerouting') else 'désactivé',
            'active' if state.get('prediction') else 'désactivée'))

    flows = directions(state)

    title('SWITCHES CORE (trafic reçu)')
    cores = {'c%d' % i: 0 for i in range(1, 5)}
    for mbps, _, target in flows:
        if target in cores:
            cores[target] += mbps
    for name, mbps in cores.items():
        add('  %s  ' % name, (bar(mbps, max(cores.values())), 'cyan'), ' %8.2f Mb/s' % mbps)

    title('LIENS LES PLUS CHARGÉS' + (' (% de la capacité)' if capacity else ''))
    busy = [f for f in flows if f[0] >= MIN_MBPS][:max_links]
    for mbps, source, target in busy:
        load = mbps / capacity if capacity else None
        color = 'cyan' if load is None else (
            'red' if load >= 0.8 else 'yellow' if load >= 0.5 else 'green')
        add('  %-5s -> %-5s ' % (source, target), (bar(mbps, capacity or busy[0][0]), color),
            ' %8.2f Mb/s' % mbps, '' if load is None else ' %4.0f %%' % (load * 100))
    if not busy:
        add(('  Aucun trafic', 'dim'))

    title('HÔTES LES PLUS ACTIFS          envoie        reçoit')
    hosts = [(h['sent_mbps'] or 0, h['received_mbps'] or 0, h) for h in state['hosts']]
    hosts = sorted((h for h in hosts if h[0] + h[1] >= MIN_MBPS), key=lambda h: -(h[0] + h[1]))
    for sent, received, host in hosts[:4]:
        add('  %-15s (%s)   %8.2f Mb/s %8.2f Mb/s' % (
            host['ip'] or host['mac'], host['switch'], sent, received))
    if not hosts:
        add(('  Aucun trafic', 'dim'))

    title('ÉVÉNEMENTS')
    for item in reversed(state['events'][-8:]):
        label, color = EVENTS.get(item['type'], (item['type'], None))
        add('  %s  ' % item['time'][11:19], ('%-14s' % label, color), ' ' + item['detail'])
    if not state['events']:
        add(('  Aucun', 'dim'))

    return lines


def render(lines, width, color):
    """Coupe chaque ligne a la largeur du terminal, puis la colore."""
    output = []
    for line in lines:
        room, text = width, ''
        for part, name in line:
            part = part[:room]
            room -= len(part)
            text += '\033[%sm%s\033[0m' % (COLORS[name], part) if color and name else part
        output.append(text)
    return output


def read_state():
    """(etat, age en secondes), ou None si rien n'est disponible."""
    path = os.path.join(DIRECTORY, 'state.json')
    try:
        with open(path, encoding='utf-8') as file:
            return json.load(file), time.time() - os.path.getmtime(path)
    except (OSError, ValueError):
        return None


def screen(max_links, width, color):
    found = read_state()
    if found is None:
        return [' En attente du contrôleur : %s introuvable' % os.path.join(DIRECTORY, 'state.json')]
    return render(build(*found, max_links), width, color)


def main():
    parser = argparse.ArgumentParser(description='Tableau de bord du réseau SDN.')
    parser.add_argument('--once', action='store_true', help='afficher une fois puis quitter')
    parser.add_argument('--links', type=int, default=8, help='nombre de liens affichés (défaut : 8)')
    args = parser.parse_args()

    if args.once:
        width = shutil.get_terminal_size().columns
        print('\n'.join(screen(args.links, width, sys.stdout.isatty())))
        return

    # Ecran secondaire, curseur masque : le terminal est rendu intact.
    sys.stdout.write('\033[?1049h\033[?25l')
    try:
        while True:
            size = shutil.get_terminal_size()
            lines = screen(args.links, size.columns, True)[:size.lines - 2]
            lines += ['', ' Ctrl+C pour quitter']
            # Chaque ligne efface le reste de l'ancienne image.
            sys.stdout.write('\033[H' + '\033[K\n'.join(lines) + '\033[K\033[J')
            sys.stdout.flush()
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write('\033[?25h\033[?1049l')


if __name__ == '__main__':
    main()
