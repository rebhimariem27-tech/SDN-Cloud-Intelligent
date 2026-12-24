#!/usr/bin/env python3
"""Full comparison: 6 scenarios, 3 strategies, 10 seeds, 180 independent runs.

Each run starts its own controller and network. For one seed, the three
strategies receive the same traffic, one after the other, so a slow drift of
the machine does not favour one of them. A finished run is never replayed:
after an interruption, start the same command again.

Usage, inside the lab container:
  python3 experiments/campaign.py [--name NAME] [--seeds 10]
                                  [--scenarios low ramp] [--strategies ecmp]

  data/campaign/NAME/runs/*.json    measurements of each run
  data/campaign/NAME/logs/*.log     its output
  data/campaign/NAME/telemetry/     records of its controller
  data/campaign/NAME/status.json    progress
"""
import argparse
import csv
import glob
import gzip
import hashlib
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path[:0] = [REPO, os.path.join(REPO, 'topology'), os.path.join(REPO, 'tests')]
LOAD = os.path.join(HERE, 'load.py')
TELEMETRY = os.path.join(REPO, 'data', 'telemetry')
REGISTRY = os.path.join(REPO, 'cloud', 'registry.json')

CAPACITY = 10            # Mb/s, links between switches
SECONDS = 30             # measured traffic
FIRST_SEED = 2026
RUN_TIMEOUT = 300
ATTEMPTS = 3

STRATEGIES = {
    'ecmp': {'SDN_REROUTE': 0, 'SDN_PREDICT': 0},
    'reactive': {'SDN_PREDICT': 0},
    'predictive': {},
}

# One sender per access switch, towards another pod
PAIRS = [(2 * i + 1, 2 * ((i + 3) % 8) + 2) for i in range(8)]
INCAST = [(i, 14) for i in (1, 3, 5, 7, 9, 11, 2, 6)]

# Scenario -> pairs of hosts, flows per pair, rate of one flow over time
SCENARIOS = {
    # 2 Mb/s per host: cost of the solution when nothing is wrong
    'low': (PAIRS, 4, [(0, 0.5), (SECONDS, 0.5)]),
    # Two large flows per host: ECMP sometimes puts them on the same path
    'elephants': (PAIRS, 2, [(0, 5.5), (SECONDS, 5.5)]),
    # From 4 to 12 Mb/s per host in 12 s
    'ramp': (PAIRS, 4, [(0, 1), (6, 1), (18, 3), (SECONDS, 3)]),
    # The same increase, at once
    'step': (PAIRS, 4, [(0, 1), (8, 1), (8, 3), (SECONDS, 3)]),
    # 14 Mb/s towards one host whose own link carries 10
    'incast': (INCAST, 1, [(0, 1.75), (SECONDS, 1.75)]),
    # A link is cut, then a web replica stops answering
    'failure': (PAIRS, 4, [(0, 1.25), (SECONDS, 1.25)]),
}
CUT_AT, FREEZE_AT = 8, 15
FILES, WEB, PROBE = ('h4', 'h14'), ('h2', 'h16'), ('h1', 'h15')


# -------------------------------------------------------------- one run

def python(*args):
    return ['python3', *map(str, args)]


def result(process, timeout=60):
    return json.loads(process.communicate(timeout=timeout)[0].decode())


def controller_pid():
    for pid in subprocess.run(['pgrep', '-f', 'controller.sdn_controller'],
                              capture_output=True, text=True).stdout.split():
        try:
            with open('/proc/%s/comm' % pid) as file:
                if file.read().startswith('python') and int(pid) != os.getpid():
                    return int(pid)
        except OSError:
            pass
    raise RuntimeError('controller not found')


def cpu_seconds(pid):
    with open('/proc/%d/stat' % pid) as file:
        fields = file.read().rsplit(')', 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK')


def route_of(net, start, port):
    """Switches crossed by the UDP flow of this source port, from its rules."""
    switch, route = net.get(start), []
    while switch is not None and switch.name not in route:
        route.append(switch.name)
        rules = switch.cmd('ovs-ofctl -O OpenFlow13 dump-flows %s' % switch.name)
        rule = next((r for r in rules.splitlines() if 'tp_src=%d' % port in r), '')
        output = re.search(r'output:"?(?:%s-eth)?(\d+)' % switch.name, rule)
        if not output:
            return route
        interface = switch.intfs[int(output.group(1))]
        ends = interface.link.intf1, interface.link.intf2
        other = (ends[1] if ends[0] is interface else ends[0]).node
        switch = other if other in net.switches else None
    return route


def published():
    with open(REGISTRY) as file:
        return sorted(json.load(file)['services']['sdn-cloud-web']['instances'])


def wait_for(condition, timeout):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if condition():
                return True
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.1)
    return False


def percentile(values, share):
    values = sorted(values)
    return values[min(len(values) - 1, int(share * len(values)))]


def summary(found):
    """Figures of the clients. A failure counts as its whole timeout: it must
    not make a strategy look faster."""
    web = [ms if ms is not None else 10000 for _, ms, _ in found['requests']]
    files = [ms if ms is not None else 1000 * SECONDS for _, ms in found['transfers']]
    return {
        'http_ms': percentile(web, 0.5), 'http_p95_ms': percentile(web, 0.95),
        'http_failed': sum(ms is None for _, ms, _ in found['requests']),
        'transfer_ms': percentile(files, 0.5), 'transfer_p95_ms': percentile(files, 0.95),
        'transfer_failed': sum(ms is None for _, ms in found['transfers']),
        'probe_loss': 100 * (1 - found['probe_received'] / found['probe_sent']),
    }


def measure_telemetry(run, begin, cut):
    """Load of the links, queue drops and decisions, during the traffic."""
    directory = os.path.join(TELEMETRY, run)

    def inside(text):
        return begin <= datetime.fromisoformat(text).timestamp() < begin + SECONDS + 1

    busiest, drops = {}, 0
    with open(os.path.join(directory, 'ports.csv'), newline='') as file:
        for row in csv.DictReader(file):
            if row['peer'][:1] in 'ace' and inside(row['time']):
                second = row['time'][:19]
                busiest[second] = max(busiest.get(second, 0), float(row['tx_mbps']) / CAPACITY)
                drops += int(row['queue_drops'])
    with open(os.path.join(directory, 'events.csv'), newline='') as file:
        events = [row for row in csv.DictReader(file) if inside(row['time'])]
    count = lambda kind: sum(row['type'] == kind for row in events)
    down = [row['detail'] for row in events if row['type'] == 'LINK_DOWN']
    loads = list(busiest.values())
    return {
        'max_load': sum(loads) / len(loads),
        'seconds_over_80': sum(load >= 0.8 for load in loads),
        'queue_drops': drops,
        'reroutes': count('REROUTE'), 'congestions': count('CONGESTION'),
        'predictions': count('PREDICTION'), 'no_effect': count('NO_EFFECT'),
        'verified': count('VERIFIED'), 'prediction_off': count('PREDICTION_OFF'),
        # Links declared lost although nobody cut them
        'false_failures': sum(not cut or not set(cut) <= set(re.findall(r'\w+', d)) for d in down),
    }


def measure(net, scenario, seed, orchestrator):
    import fat_tree_cloud
    import traffic
    from topology.link_capacity import limit_access, limit_links

    udp = os.path.abspath(traffic.__file__)
    pairs, flows, points = SCENARIOS[scenario]
    limit_links(net, CAPACITY)
    if scenario == 'incast':
        link = net.get('h14').defaultIntf().link
        for end in (link.intf1, link.intf2):
            limit_access(end, CAPACITY)

    balancer, frozen, cut = None, None, None
    try:
        orchestrator.configure_replicas()
        orchestrator.start_monitoring()
        if not wait_for(lambda: published() == ['web1', 'web2'], 40):
            raise RuntimeError('web replicas not published')
        balancer = fat_tree_cloud.start_balancer(net)

        # Every host sends something, so that the controller knows them all
        for a, b in {*pairs, *((int(x[1:]), int(y[1:])) for x, y in (FILES, WEB, PROBE))}:
            net.get('h%d' % a).cmd('ping -c 2 -i 0.2 -W 1 10.0.0.%d' % b)
        web = lambda: b'200' in subprocess.check_output(
            ['mnexec', '-a', str(net.get('h2').pid), 'curl', '-s', '-m', '2', '-o', '/dev/null',
             '-w', '%{http_code}', 'http://10.0.0.16:8088/info'])
        def web_ready():
            try:
                return web()
            except subprocess.CalledProcessError:
                return False
        if not wait_for(web_ready, 20):
            raise RuntimeError('web application not reachable')
        time.sleep(2)

        numbers = random.Random(seed).sample(range(32768, 60999), len(pairs) * flows)
        popen = lambda host, *args: net.get(host).popen(python(*args), stdout=subprocess.PIPE)
        sinks = [popen('h%d' % b, udp, 'receive', SECONDS + 4) for b in sorted({b for _, b in pairs})]
        files_sink = popen(FILES[1], LOAD, 'serve', SECONDS + 20)
        probe_sink = popen(PROBE[1], LOAD, 'listen', SECONDS + 4)
        time.sleep(1)

        pid = controller_pid()
        used, begin = cpu_seconds(pid), time.time()
        profile = ','.join('%g:%g' % p for p in points)
        sources = [popen('h%d' % a, udp, 'profile', '10.0.0.%d' % b, profile, *numbers[i * flows:(i + 1) * flows])
                   for i, (a, b) in enumerate(pairs)]
        files = popen(FILES[0], LOAD, 'transfers', net.get(FILES[1]).IP(), SECONDS, seed)
        requests = popen(WEB[0], LOAD, 'http', net.get(WEB[1]).IP(), 8088, SECONDS, seed)
        port = 20000 + seed % 1000
        probe = popen(PROBE[0], LOAD, 'probe', net.get(PROBE[1]).IP(), SECONDS, port)

        found = {}
        if scenario == 'failure':
            time.sleep(max(0, begin + CUT_AT - time.time()))
            route = route_of(net, 'e1_1', port)
            if len(route) != 5:
                raise RuntimeError('route of the probe not found: %s' % route)
            cut = route[1], route[2]
            cut_time = time.time()
            net.configLinkStatus(*cut, 'down')
            print('Link %s - %s cut' % cut, flush=True)
            time.sleep(max(0, begin + FREEZE_AT - time.time()))
            frozen = int(subprocess.check_output(['docker', 'inspect', '-f', '{{.State.Pid}}', 'mn.web1']))
            os.kill(frozen, signal.SIGSTOP)
            stopped = time.time()
            if wait_for(lambda: published() == ['web2'], 20):
                found['replica_removed_s'] = time.time() - stopped

        sent = flows * sum(sum(result(s).values()) for s in sources)
        cpu = 100 * (cpu_seconds(pid) - used) / (time.time() - begin)
        cells = [cell for s in sinks for flow in result(s).values() for cell in flow.values()]
        received = sum(n for n, _ in cells)
        silence = result(probe_sink)
        if cut:
            after = [ms for start, ms in silence['gaps'] if cut_time - 0.5 <= start <= cut_time + 5]
            found['recovery_ms'] = max(after, default=0)
        found.update(
            sent_mbps=sent * traffic.FRAME * 8 / 1e6 / SECONDS,
            goodput_mbps=received * traffic.PAYLOAD * 8 / 1e6 / SECONDS,
            loss=100 * (1 - received / sent),
            delay_ms=sum(n * d for n, d in cells) / received,
            transfers=result(files), requests=result(requests),
            probe_sent=result(probe), probe_received=silence['received'],
            controller_cpu=cpu, begin=begin, cut=cut,
        )
        files_sink.kill()
        return found
    finally:
        if frozen:
            os.kill(frozen, signal.SIGCONT)
        fat_tree_cloud.stop_balancer(balancer)
        orchestrator.stop_monitoring()


def single(scenario, strategy, seed, output):
    """One run, in its own process."""
    import fat_tree_cloud
    import test_arp as base
    cloud, found = {}, {}

    def network():
        net, cloud['orchestrator'] = fat_tree_cloud.create_network()
        return net

    def tests(net):
        found.update(measure(net, scenario, seed, cloud['orchestrator']))
        with open(os.path.join(TELEMETRY, 'state.json')) as file:
            found['run'] = json.load(file)['run']
        time.sleep(1.5)
        found.update(measure_telemetry(found['run'], found['begin'], found['cut']))

    sys.argv[1:] = ['--python', sys.executable if 'venv' in sys.executable else '/opt/venv/bin/python']
    base.main(tests=tests, network=network, env=dict(STRATEGIES[strategy], SDN_LINK_CAPACITY=CAPACITY))
    if 'loss' not in found:
        sys.exit(1)
    found.update(summary(found), scenario=scenario, strategy=strategy, seed=seed)
    with open(output + '.part', 'w') as file:
        json.dump(found, file)
    os.replace(output + '.part', output)


# --------------------------------------------------------- the campaign

def code_version():
    """Changes when the controller or the campaign changes."""
    digest = hashlib.sha256()
    for path in sorted(glob.glob(os.path.join(REPO, 'controller', '**', '*.py'), recursive=True)
                       + glob.glob(os.path.join(HERE, '*.py')) + [os.path.join(REPO, 'prediction', 'model.json')]):
        with open(path, 'rb') as file:
            digest.update(file.read())
    return digest.hexdigest()[:12]


def machine():
    """Processor and memory: runs of two computers cannot be compared."""
    with open('/proc/cpuinfo') as file:
        model = next((line.split(':', 1)[1].strip() for line in file if line.startswith('model name')), 'unknown')
    memory = os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2 ** 30
    return '%s, %d threads, %.0f GB' % (model, os.cpu_count(), memory)


def check_same_conditions(folder, version, computer):
    for path in glob.glob(os.path.join(folder, 'runs', '*.json')):
        with open(path) as file:
            found = json.load(file)
        if found.get('version') != version:
            sys.exit('The code changed since the first runs of this comparison.\n'
                     'Use another name to start a new one: --name NAME')
        if found.get('machine') != computer:
            sys.exit('The first runs come from another computer (%s).\n'
                     'Use another name to start a new one: --name NAME' % found.get('machine'))


def suspended():
    """Seconds this computer has slept since it started."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)


def clean():
    subprocess.run('mn -c; docker ps -aq --filter name=mn. | xargs -r docker rm -f',
                   shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for path in glob.glob('/tmp/sdn-controller-*.log'):
        os.remove(path)


def keep_telemetry(run, folder):
    """Move the records of a run out of the list of the dashboard."""
    source, target = os.path.join(TELEMETRY, run), os.path.join(folder, 'telemetry', run)
    if not os.path.isdir(source):
        return
    shutil.move(source, target)
    ports = os.path.join(target, 'ports.csv')
    with open(ports, 'rb') as plain, gzip.open(ports + '.gz', 'wb') as packed:
        shutil.copyfileobj(plain, packed)
    os.remove(ports)


def campaign(args):
    folder = os.path.join(REPO, 'data', 'campaign', args.name)
    for name in ('runs', 'logs', 'telemetry'):
        os.makedirs(os.path.join(folder, name), exist_ok=True)
    version, computer = code_version(), machine()
    check_same_conditions(folder, version, computer)
    plan = []
    for number in range(args.seeds):
        for scenario in args.scenarios:
            # The first strategy changes with the seed
            order = args.strategies[number % len(args.strategies):] + args.strategies[:number % len(args.strategies)]
            plan += [(scenario, strategy, FIRST_SEED + number) for strategy in order]
    path_of = lambda job: os.path.join(folder, 'runs', '%s-%s-%d.json' % job)
    todo = [job for job in plan if not os.path.exists(path_of(job))]
    print('%d runs, %d already done, version %s' % (len(plan), len(plan) - len(todo), version), flush=True)

    durations, failed = [], []
    for position, job in enumerate(todo):
        name, started = '%s-%s-%d' % job, time.monotonic()
        with open(os.path.join(folder, 'status.json'), 'w') as file:
            json.dump({'total': len(plan), 'done': len(plan) - len(todo) + position - len(failed),
                       'current': name, 'failed': failed, 'version': version,
                       'seconds_per_run': sum(durations) / len(durations) if durations else None}, file)
        for attempt in range(1, ATTEMPTS + 1):
            clean()
            asleep = suspended()
            with open(os.path.join(folder, 'logs', name + '.log'), 'w') as log:
                child = subprocess.Popen([sys.executable, os.path.abspath(__file__), '--single', *map(str, job), path_of(job)],
                                         stdout=log, stderr=log, start_new_session=True)
                try:
                    child.wait(timeout=RUN_TIMEOUT)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
            # A run during which the computer slept is not a measurement
            if suspended() - asleep > 1 and os.path.exists(path_of(job)):
                os.remove(path_of(job))
            if os.path.exists(path_of(job)):
                break
            print('%s: attempt %d failed' % (name, attempt), flush=True)
        else:
            failed.append(name)
            continue
        with open(path_of(job)) as file:
            found = json.load(file)
        found.update(version=version, machine=computer, attempts=attempt)
        with open(path_of(job), 'w') as file:
            json.dump(found, file)
        keep_telemetry(found['run'], folder)
        durations.append(time.monotonic() - started)
        left = (len(todo) - position - 1) * sum(durations) / len(durations)
        print('[%d/%d] %-28s loss %5.2f %%  %2d moves  %3.0f s, %.1f h left' % (
            len(plan) - len(todo) + position + 1, len(plan), name, found['loss'], found['reroutes'],
            durations[-1], left / 3600), flush=True)
    clean()
    with open(os.path.join(folder, 'status.json'), 'w') as file:
        json.dump({'total': len(plan), 'done': len(plan) - len(failed), 'current': None,
                   'failed': failed, 'version': version}, file)
    print('Finished, %d run(s) failed: %s' % (len(failed), ' '.join(failed)), flush=True)
    return 1 if failed else 0


if __name__ == '__main__':
    if sys.argv[1:2] == ['--single']:
        single(sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5])
        sys.exit()
    parser = argparse.ArgumentParser(description='Comparison of the three strategies')
    parser.add_argument('--name', default='final')
    parser.add_argument('--seeds', type=int, default=10)
    parser.add_argument('--scenarios', nargs='+', choices=SCENARIOS, default=list(SCENARIOS))
    parser.add_argument('--strategies', nargs='+', choices=STRATEGIES, default=list(STRATEGIES))
    sys.exit(campaign(parser.parse_args()))
