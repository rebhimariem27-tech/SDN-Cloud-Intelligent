#!/usr/bin/env python3
"""Web dashboard of the SDN network: HTTP server.

Reads the files written by the controller and the orchestrator, and never
writes anything. It works without the network: recorded runs can be replayed.

    data/telemetry/state.json     live state, replaced every second
    data/telemetry/<date>/        recorded runs
    cloud/manifest.yaml           expected web replicas
    cloud/registry.json           healthy web replicas
    data/cloud/nginx.json         requests sent to each replica by Nginx
    data/campaign/<name>/         results and recordings of the full comparison

Usage: python3 dashboard/server.py [--host 127.0.0.1] [--port 8050]
"""
import argparse
import csv
import gzip
import json
import os
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATIC = os.path.join(HERE, 'static')
TELEMETRY = os.environ.get('SDN_TELEMETRY_DIR', os.path.join(ROOT, 'data', 'telemetry'))
CLOUD = os.path.join(ROOT, 'cloud')
CAMPAIGNS = os.path.join(ROOT, 'data', 'campaign')
BALANCER = os.path.join(ROOT, 'data', 'cloud', 'nginx.json')

CARRY = 2000             # ms a recorded measure stays valid without a newer one
HISTORY = 900            # seconds kept in memory
STALE = 4.0              # without news for this long, the controller is stopped
REGISTRY_STALE = 20.0    # the orchestrator refreshes healthy replicas every 5 s
RUN_NAME = re.compile(r'\d{8}-\d{6}')
CAMPAIGN_NAME = re.compile(r'[A-Za-z0-9_-]+')
# Long lists, not shown on the page
RAW = ('transfers', 'requests')
TYPES = {'.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
         '.js': 'text/javascript; charset=utf-8', '.woff2': 'font/woff2',
         '.svg': 'image/svg+xml'}


def fat_tree_links():
    """The 32 links between switches, upper switch first."""
    links = []
    for pod in range(1, 5):
        for i in (1, 2):
            agg = 'a%d_%d' % (pod, i)
            links += [('c%d' % c, agg) for c in (2 * i - 1, 2 * i)]
            links += [(agg, 'e%d_%d' % (pod, j)) for j in (1, 2)]
    return links


LINKS = fat_tree_links()
POSITION = {}
for number, (upper, lower) in enumerate(LINKS):
    POSITION[upper, lower] = (number, 0)
    POSITION[lower, upper] = (number, 1)
SWITCHES = sorted({name for link in LINKS for name in link})


def milliseconds(text):
    return int(datetime.fromisoformat(text).timestamp() * 1000)


def read_json(path):
    try:
        with open(path, encoding='utf-8') as file:
            return json.load(file)
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- live state

def replicas():
    """Replicas of the manifest, with their state in the registry."""
    try:
        with open(os.path.join(CLOUD, 'manifest.yaml'), encoding='utf-8') as file:
            application = yaml.safe_load(file)['application']
        expected = application['replicas']
    except (OSError, KeyError, TypeError, yaml.YAMLError):
        return []
    registry = read_json(os.path.join(CLOUD, 'registry.json')) or {}
    healthy = registry.get('services', {}).get(application['name'], {}).get('instances', {})
    try:
        age = time.time() - os.path.getmtime(os.path.join(CLOUD, 'registry.json'))
    except OSError:
        age = None

    found = []
    for replica in expected:
        record = healthy.get(replica['name'])
        checked = None
        if record:
            checked = datetime.fromisoformat(record['last_check'])
            recent = (datetime.now(timezone.utc) - checked).total_seconds() < REGISTRY_STALE
        found.append({
            'name': replica['name'], 'pod': replica['pod'], 'switch': replica['switch'],
            'ip': replica['ip'].split('/')[0], 'port': application['port'],
            'healthy': bool(record and recent),
            'checked': int(checked.timestamp() * 1000) if checked else None,
        })
    # Every replica is out and nothing was written lately: not deployed
    deployed = any(r['healthy'] for r in found) or (age is not None and age < 300 and not healthy)
    return found if deployed else []


def frame_of(state):
    """Compact state at one moment. A missing link is null."""
    links = [None] * len(LINKS)
    for link in state['links']:
        place = POSITION.get((link['a'], link['b']))
        if place:
            rates = [link['a_to_b_mbps'] or 0, link['b_to_a_mbps'] or 0]
            links[place[0]] = rates[::-1] if place[1] else rates
    frame = {
        't': milliseconds(state['time']),
        'links': links,
        'hosts': {h['ip']: [h['sent_mbps'] or 0, h['received_mbps'] or 0]
                  for h in state['hosts'] if h['ip']},
        'off': [s for s in SWITCHES if s not in state.get('switch_names', SWITCHES)],
    }
    if state.get('capacity_mbps'):
        frame['drops'] = sum((link.get(way) or 0) for link in state['links']
                             for way in ('a_to_b_drops', 'b_to_a_drops'))
    for name in ('congested', 'expected', 'lsp', 'moved'):
        if state.get(name):
            frame[name] = state[name]
    services = replicas()
    if services:
        frame['services'] = services
        balancer = read_json(BALANCER)
        if balancer:
            frame['balancer'] = balancer
    return frame


def settings_of(state):
    names = ('capacity_mbps', 'ecmp', 'rerouting', 'prediction', 'qos')
    return {name: state.get(name) for name in names}


class Live:
    """Keeps the last minutes of the network and wakes the connected pages."""

    def __init__(self):
        self.changed = threading.Condition()
        self.frames = deque(maxlen=HISTORY)
        self.events = deque(maxlen=400)
        self.known = set()
        self.settings = {}
        self.sequence = 0
        self.run = None
        self.starts = 0          # number of controller starts seen
        self.modified = 0.0

    def watch(self):
        path = os.path.join(TELEMETRY, 'state.json')
        while True:
            try:
                modified = os.path.getmtime(path)
                if modified != self.modified:
                    state = read_json(path)
                    if state:
                        self.modified = modified
                        self.add(state)
            except OSError:
                pass
            except (KeyError, TypeError, ValueError) as exc:
                print('state.json ignored: %r' % exc, flush=True)
            time.sleep(0.25)

    def add(self, state):
        frame = frame_of(state)
        if state.get('run') != self.run:
            # The controller was restarted: another network begins
            with self.changed:
                self.run = state.get('run')
                self.starts += 1
                self.frames.clear()
                self.events.clear()
                self.known.clear()
        fresh = []
        for event in state['events']:
            key = event['time'], event['type'], event['detail']
            if key not in self.known:
                self.known.add(key)
                fresh.append({'t': milliseconds(event['time']), 'type': event['type'],
                              'detail': event['detail']})
        with self.changed:
            self.frames.append(frame)
            self.events.extend(fresh)
            self.settings = settings_of(state)
            self.sequence += 1
            self.changed.notify_all()

    def running(self):
        return time.time() - self.modified < STALE

    def snapshot(self):
        with self.changed:
            return self.sequence, self.starts, {
                'links': LINKS, 'settings': self.settings, 'running': self.running(),
                'frames': list(self.frames), 'events': list(self.events),
            }


# ------------------------------------------------------------- recorded runs

def run_directories():
    try:
        names = [n for n in os.listdir(TELEMETRY) if RUN_NAME.fullmatch(n)]
    except OSError:
        return []
    return sorted((n for n in names if os.path.isfile(os.path.join(TELEMETRY, n, 'ports.csv'))),
                  reverse=True)


def folder_of(run):
    """Directory of a recorded run, or None. Those of a comparison are apart."""
    if not RUN_NAME.fullmatch(run):
        return None
    for folder in [os.path.join(TELEMETRY, run)] + [
            os.path.join(CAMPAIGNS, name, 'telemetry', run) for name in list_campaigns()]:
        if any(os.path.isfile(os.path.join(folder, name)) for name in ('ports.csv', 'ports.csv.gz')):
            return folder
    return None


def open_ports(folder):
    """The measurements of a run. A comparison compresses them."""
    plain = os.path.join(folder, 'ports.csv')
    if os.path.isfile(plain):
        return open(plain, newline='', encoding='utf-8')
    return gzip.open(plain + '.gz', 'rt', newline='', encoding='utf-8')


def read_events(folder):
    try:
        with open(os.path.join(folder, 'events.csv'), newline='', encoding='utf-8') as file:
            return [{'t': milliseconds(row['time']), 'type': row['type'], 'detail': row['detail']}
                    for row in csv.DictReader(file)]
    except (OSError, KeyError, ValueError):
        return []


def shutdown_time(events):
    """Moment the network was stopped, or None.

    Stopping it ends the run with a burst of lost switches and links: these
    are not failures. A single stopped switch loses 4 links at most.
    """
    begin, lost = None, 0
    for event in reversed(events):
        if event['type'] in ('SWITCH_DOWN', 'LINK_DOWN'):
            lost += 1
        elif event['type'] not in ('LINK_UP', 'CONGESTION_END'):
            break
        # The first loss of the burst, not an earlier isolated event
        if event['type'] != 'LINK_UP' and (begin is None or begin - event['t'] < 5000):
            begin = event['t']
        elif event['type'] != 'LINK_UP':
            break
    return begin if lost >= 10 else None


def last_measure(run):
    """Time of the last line of ports.csv, without reading the whole file."""
    with open(os.path.join(TELEMETRY, run, 'ports.csv'), 'rb') as file:
        file.seek(0, os.SEEK_END)
        file.seek(max(0, file.tell() - 4096))
        lines = file.read().decode(errors='replace').splitlines()
    try:
        return milliseconds(lines[-1].split(',')[0])
    except (IndexError, ValueError):
        return None


def list_runs():
    found = []
    for run in run_directories():
        events = read_events(os.path.join(TELEMETRY, run))
        start = datetime.strptime(run, '%Y%m%d-%H%M%S').timestamp() * 1000
        end = shutdown_time(events) or last_measure(run) or start
        kinds = [event['type'] for event in events if event['t'] <= end]
        # A controller started without any network leaves an empty run
        if 'SWITCH_UP' not in kinds:
            continue
        found.append({
            'id': run, 'start': int(start), 'seconds': max(0, int((end - start) / 1000)),
            'congestions': kinds.count('CONGESTION'), 'reroutes': kinds.count('REROUTE'),
            'failures': kinds.count('RECOVERY'),
        })
    return found


def compared_runs():
    """Runs of the comparisons whose recording can be replayed."""
    found = []
    for name in list_campaigns():
        for run in load_campaign(name)['runs']:
            if os.path.isfile(os.path.join(CAMPAIGNS, name, 'telemetry', str(run.get('run')), 'ports.csv.gz')):
                found.append({'id': run['run'], 'comparison': name,
                              **{key: run[key] for key in ('scenario', 'strategy', 'seed', 'loss')}})
    return found


def names_in(detail):
    """('a1_1', 'c1') from 'a1_1 - c1 (port down)' or 'a1_1 -> c1 at 90 %'."""
    found = re.match(r'(\w+) ->? (\w+)', detail)
    return found.groups() if found else None


def load_run(run):
    """Rebuilds the frames of a recorded run from its CSV files."""
    folder = folder_of(run)
    events = read_events(folder)
    seconds, drops = {}, {}
    with open_ports(folder) as file:
        for row in csv.DictReader(file):
            links, hosts = seconds.setdefault(row['time'][:19], ({}, {}))
            place = POSITION.get((row['switch'], row['peer']))
            if place:
                links[place] = float(row['tx_mbps'])
                # Runs recorded before the queues were measured have no column
                if row.get('queue_drops'):
                    second = row['time'][:19]
                    drops[second] = drops.get(second, 0) + int(row['queue_drops'])
            elif row['peer'].count('.') == 3:
                hosts[row['peer']] = [float(row['rx_mbps']), float(row['tx_mbps'])]

    frames, up, on, waiting, last = [], set(), set(), deque(events), {}
    congested, expected = [], []
    for moment in sorted(seconds):
        now = milliseconds(moment) + 999
        while waiting and waiting[0]['t'] <= now:
            event = waiting.popleft()
            kind, link = event['type'], names_in(event['detail'])
            if kind == 'SWITCH_UP':
                on.add(event['detail'])
            elif kind == 'SWITCH_DOWN':
                on.discard(event['detail'])
            elif link and kind == 'LINK_UP':
                up.add(POSITION[link][0])
            elif link and kind == 'LINK_DOWN':
                up.discard(POSITION[link][0])
            elif link and kind == 'CONGESTION':
                congested.append(list(link))
            elif link and kind == 'CONGESTION_END' and list(link) in congested:
                congested.remove(list(link))
        # The answers of the switches do not all fall in the right second: a port
        # without a measure keeps the previous one for a moment
        for values in seconds[moment]:
            last.update((key, (now, value)) for key, value in values.items())
        recent = {key: value for key, (since, value) in last.items() if now - since <= CARRY}
        links = {key: value for key, value in recent.items() if isinstance(key, tuple)}
        hosts = {key: value for key, value in recent.items() if isinstance(key, str)}
        frame = {
            't': now - 999,
            'links': [[links.get((i, 0), 0), links.get((i, 1), 0)] if i in up else None
                      for i in range(len(LINKS))],
            'hosts': hosts,
            'off': [s for s in SWITCHES if s not in on],
        }
        if moment in drops:
            frame['drops'] = drops[moment]
        alive = [pair for pair in congested if POSITION[tuple(pair)][0] in up]
        if alive:
            frame['congested'] = alive
        frames.append(frame)

    # Skip the seconds before the network was complete
    first = next((i for i, f in enumerate(frames) if None not in f['links']), 0)
    end = shutdown_time(events) or float('inf')
    frames = [f for f in frames[first:] if f['t'] + 999 < end]
    begin = frames[0]['t'] if frames else 0
    settings = read_json(os.path.join(folder, 'run.json')) or {}
    return {'links': LINKS, 'settings': settings, 'running': False, 'frames': frames,
            'events': [e for e in events if begin <= e['t'] < end]}


# --------------------------------------------------------------- comparison

def list_campaigns():
    """Names of the comparisons, the most recent first."""
    try:
        names = [n for n in os.listdir(CAMPAIGNS) if CAMPAIGN_NAME.fullmatch(n)
                 and os.path.isdir(os.path.join(CAMPAIGNS, n, 'runs'))]
    except OSError:
        return []
    return sorted(names, key=lambda n: os.path.getmtime(os.path.join(CAMPAIGNS, n, 'runs')), reverse=True)


def load_campaign(name):
    folder = os.path.join(CAMPAIGNS, name)
    runs = []
    for file in sorted(os.listdir(os.path.join(folder, 'runs'))):
        found = read_json(os.path.join(folder, 'runs', file)) if file.endswith('.json') else None
        if found:
            runs.append({key: value for key, value in found.items() if key not in RAW})
    status = read_json(os.path.join(folder, 'status.json')) or {}
    try:
        status['age'] = time.time() - os.path.getmtime(os.path.join(folder, 'status.json'))
    except OSError:
        pass
    return {'name': name, 'status': status, 'runs': runs}


# --------------------------------------------------------------------- HTTP

live = Live()


class Handler(BaseHTTPRequestHandler):

    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path == '/api/live':
                self.stream()
            elif path == '/api/runs':
                self.send_json(list_runs() + compared_runs())
            elif path == '/api/campaigns':
                self.send_json(list_campaigns())
            elif path.startswith('/api/campaigns/'):
                name = path.rsplit('/', 1)[1]
                if name in list_campaigns():
                    self.send_json(load_campaign(name))
                else:
                    self.send_json({'error': 'unknown comparison'}, 404)
            elif path.startswith('/api/runs/'):
                run = path.rsplit('/', 1)[1]
                if folder_of(run):
                    self.send_json(load_run(run))
                else:
                    self.send_json({'error': 'unknown run'}, 404)
            else:
                self.send_file('index.html' if path == '/' else path.lstrip('/'))
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, value, status=200):
        self.reply(json.dumps(value, separators=(',', ':')).encode(), 'application/json', status)

    def send_file(self, name):
        path = os.path.realpath(os.path.join(STATIC, name))
        kind = TYPES.get(os.path.splitext(path)[1])
        if not path.startswith(STATIC + os.sep) or not kind or not os.path.isfile(path):
            self.send_json({'error': 'not found'}, 404)
            return
        with open(path, 'rb') as file:
            self.reply(file.read(), kind)

    def reply(self, body, kind, status=200):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def stream(self):
        """Server-sent events: the whole history once, then each new second."""
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        starts = None
        while True:
            if starts != live.starts:
                sequence, starts, snapshot = live.snapshot()
                self.push('start', snapshot)
                seen = snapshot['events'][-1] if snapshot['events'] else None
            with live.changed:
                live.changed.wait_for(lambda: live.sequence != sequence, timeout=2)
                if live.starts != starts:
                    continue
                if live.sequence == sequence:
                    update = {'running': live.running()}
                else:
                    missed = min(live.sequence - sequence, len(live.frames))
                    events = list(live.events)
                    if seen in events:
                        events = events[len(events) - events[::-1].index(seen):]
                    update = {'running': True, 'settings': live.settings,
                              'frames': list(live.frames)[-missed:], 'events': events}
                    sequence = live.sequence
                    seen = events[-1] if events else seen
            self.push('update', update)

    def push(self, name, value):
        text = 'event: %s\ndata: %s\n\n' % (name, json.dumps(value, separators=(',', ':')))
        self.wfile.write(text.encode())
        self.wfile.flush()

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description='Web dashboard of the SDN network')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8050)
    args = parser.parse_args()
    threading.Thread(target=live.watch, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    print('Dashboard: http://localhost:%d' % args.port, flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
