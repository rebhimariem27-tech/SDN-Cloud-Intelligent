# SDN-Cloud-Intelligent

A software-defined data centre network with a small cloud layer on top. An OS-Ken controller discovers and routes a k=4 Fat-Tree of Open vSwitch switches over OpenFlow 1.3, and an orchestrator deploys Docker web replicas into that network and monitors their health.

ENIT project.

## Try it online

**<https://sdn-cloud-intelligent.vercel.app>**

[![Dashboard replaying a congestion on the Fat-Tree network](docs/evidence/14-online-dashboard.png)](https://sdn-cloud-intelligent.vercel.app)

Nothing to install: the site replays the 180 real runs of our comparison, recorded in the lab. The page is in French.

1. A run starts by itself. The dots are packets: the closer they are, the busier the link. Red means congestion.
2. Choose a traffic scenario, for example *Montée progressive* (progressive rise) or *Pannes* (failures).
3. Switch between *ECMP*, *Réactif* (reactive) and *Prédictif* (predictive). The traffic is the same, and the replay goes on from the same moment. The share of lost packets is under each name.
4. Click a link to see its load, or a *Flux déplacé* (moved flow) in the log to see its new path.
5. *Tous les résultats* shows every run as a dot. Click one to replay it.

The page follows the light or dark theme of your system, and the *Thème clair* / *Thème sombre* button changes it.

The site shows recordings only. To run the network yourself and watch it live, follow the quick start below.

## Features

- **Fat-Tree topology:** 20 switches, 16 hosts and 48 links, built with Mininet.
- **Link discovery:** the controller sends LLDP packets every 2 seconds to find switch-to-switch links.
- **Host discovery:** host IP, MAC and location are learned from ARP and IPv4 traffic.
- **ARP handling:** requests for known hosts go straight to the target. Unknown targets are flooded to access ports only, which avoids loops. The location of a host is updated when it moves or when its IP is taken over by another host.
- **ECMP routing:** shortest paths are computed on a NetworkX graph, and each flow is assigned to one of them by a hash of its MAC addresses, protocol and TCP/UDP ports. Rules are installed on each switch along the path.
- **Failure recovery:** failed links and switches are removed from the graph, the affected rules are deleted, and traffic takes another path. Links and switches that return are added back automatically.
- **Telemetry:** throughput, drops and errors of every switch port are recorded each second, with the network events.
- **Terminal dashboard:** live view of the network state, busiest links, active hosts and failures.
- **Congestion control:** links that stay overloaded are detected, and large flows are moved to a less loaded path.
- **Congestion prediction:** a small machine learning model announces overloads, so that flows are moved before packets are lost.
- **MPLS QoS:** priority traffic follows labelled paths and has its own queue on every link.
- **Cloud replicas:** Docker containers are described in a YAML manifest and attached to edge switches with Containernet.
- **Health monitoring:** each replica is probed over HTTP through the emulated network. Only healthy replicas stay in the service registry.
- **Load balancing:** Nginx, in `h16`, shares the requests between the healthy replicas.
- **Web dashboard:** animated live map of the network, timeline that can be rewound, replay of past runs, and results of the comparison.

## Quick start with Docker

The only requirement is Docker. Every version is fixed in the images, and nothing is installed on the machine.

```bash
docker compose up -d --build --wait                                                      # lab and dashboard
docker compose exec -e SDN_LINK_CAPACITY=10 lab python3 controller/run.py                 # terminal 1
docker compose exec lab python3 topology/fat_tree_cloud.py --capacity 10                  # terminal 2
```

Then open <http://localhost:8050>. Run the tests with `docker compose exec lab tests/run_all.sh`, or only some of them by adding their names, for example `failures qos`. All the commands, scenario by scenario, are in [commands.md](commands.md). The proof of each result is in [docs/evidence.md](docs/evidence.md).

The lab container is privileged, because Mininet creates network interfaces and switches. The dashboard container has no privilege and only reads the measurements.

The rest of this file also applies to an installation without Docker.

## Architecture

| Layer | Switches | Names | DPIDs (decimal) |
|---|---|---|---|
| Core | 4 | `c1` to `c4` | 1 to 4 |
| Aggregation | 8 | `a1_1` to `a4_2` | 101 to 108 |
| Edge | 8 | `e1_1` to `e4_2` | 201 to 208 |

Each of the 4 pods has 2 aggregation switches, 2 edge switches and 4 hosts. Hosts `h1` to `h16` use `10.0.0.1` to `10.0.0.16`.

The default manifest adds two replicas:

| Replica | IP | Edge switch | Pod |
|---|---|---|---|
| `web1` | `10.0.0.101` | `e1_1` | `pod-1` |
| `web2` | `10.0.0.102` | `e3_2` | `pod-3` |

### Flow tables

| Table | Priority | Match | Action |
|---|---|---|---|
| 0 | 400 | LLDP | Send to controller |
| 0 | 300 | ARP | Send to controller |
| 0 | 0 | Anything else | Go to table 1 |
| 1 | 110 | IPv4 with DSCP 46, same fields as below | Push an MPLS label, forward to the next hop |
| 1 | 110 | MPLS label and input port | Forward, the last switch removes the label |
| 1 | 100 | IPv4 with input port, MAC addresses, protocol and TCP/UDP ports | Forward to the next hop |
| 1 | 0 | Anything else | Send to controller, at most 100 packets per second and per switch |

Forwarding rules expire after 30 seconds idle, or 60 seconds in total.

### Congestion control

This is off by default, because the links between switches have no limit. To turn it on, give the same capacity, in Mb/s, to the network and to the controller:

```bash
sudo python3 topology/fat_tree.py --capacity 10
```

```bash
export SDN_LINK_CAPACITY=10    # then start the controller in the same terminal
```

1. A link that carries at least 80 % of its capacity for 3 seconds is congested. It is free again after 3 seconds at 70 % or less.
2. The controller reads the flow counters of the switch and measures each flow over about 2 seconds.
3. It moves the largest flow for which another shortest path would be clearly less loaded, then waits 4 seconds before moving another one.

Set `SDN_REROUTE=0` to detect congestion without moving flows. The limits use Linux `tc`, and LLDP packets go first, so that a saturated link is not mistaken for a failed one.

### Congestion prediction

Detection only reacts once a link is overloaded. With a trained model, the controller also estimates, every second and for each link, the probability that it exceeds 80 % of its capacity within 5 seconds, from its last 6 measurements. After two warnings in a row, it logs `[PREDICTION]` and moves a flow in the same way.

The model is a logistic regression trained with scikit-learn on traffic recorded in Mininet. It is saved in `prediction/model.json`, so the controller itself does not need scikit-learn. To train it:

```bash
sudo python3 prediction/collect.py --python .venv-osken/bin/python
python3 -m venv .venv-ml
.venv-ml/bin/pip install scikit-learn
.venv-ml/bin/python prediction/train.py
```

`train.py` compares the model with simpler and more complex methods, on the end of the recording, which is not used for training. The prediction is active when `SDN_LINK_CAPACITY` is set and the model exists. Set `SDN_PREDICT=0` to turn it off.

### MPLS QoS

IP packets marked DSCP 46 (Expedited Forwarding, usually voice) are priority traffic. The first switch of the path pushes an MPLS label, the next ones forward on the label only, and the last one removes it. The controller gives one label to each flow and logs its path with `[LSP]`.

The class is written in the TC bits of the label (value 5). On links limited with `--capacity`, `tc` sends these packets before the normal traffic, so they keep a short delay when the link is full. Priority flows are never moved by congestion control: it moves the normal flows instead.

This is active when `SDN_LINK_CAPACITY` is set. Set `SDN_QOS=0` to treat all packets the same way.

### Failure recovery

| Failure | Detection |
|---|---|
| Link or port down | OpenFlow port status message, immediately |
| Link that stays up but loses all packets | No LLDP received for 4 cycles, about 8 to 10 seconds |
| Switch stopped | Loss of its OpenFlow connection |

The controller logs `[LINK DOWN]`, deletes all path rules, and computes a new path for the next packet of each flow. `[RECOVERY]` gives the delay between the detection and the first rerouted packet. While something is missing, the topology is reported as `[TOPOLOGY DEGRADED]`.

Each host has a single edge switch, so its hosts stay unreachable while that switch is down.

## Project structure

```text
.
├── cloud/
│   ├── app.py                    # HTTP application run by each replica
│   ├── Dockerfile                # Replica image
│   ├── manifest.yaml             # Replica definitions
│   ├── orchestrator.py           # Deployment and health monitoring
│   ├── service_registry.py       # JSON registry of healthy replicas
│   └── nginx/nginx_registry.py   # Load balancer that follows the registry
├── controller/
│   ├── run.py                    # Starts the controller, with any os-ken version
│   ├── sdn_controller.py         # Controller application
│   ├── settings.py               # Settings shared by several modules
│   ├── discovery/                # LLDP link discovery and host discovery
│   ├── monitoring/               # Telemetry and terminal dashboard
│   ├── routing/                  # ARP, forwarding, congestion and prediction
│   └── topology/                 # NetworkX network graph
├── dashboard/                    # Web dashboard: server and page
├── docker/                       # Images of the lab and of the dashboard
├── docs/                         # Evidence: screenshots and test outputs
├── experiments/                  # Full comparison: 6 scenarios, 3 strategies
├── prediction/
│   ├── collect.py                # Record varied traffic in Mininet
│   ├── train.py                  # Train and evaluate the model
│   └── model.json                # Trained model, read by the controller
├── tests/
│   ├── test_arp.py               # End-to-end ARP test in Mininet
│   ├── test_comparison.py        # Four routing strategies, same traffic
│   ├── test_congestion.py        # Same overload with and without rerouting
│   ├── test_ecmp.py              # Flow distribution over the core switches
│   ├── test_failures.py          # Link and switch failures in Mininet
│   ├── test_prediction.py        # Reactive against predictive rerouting
│   ├── test_qos.py               # Priority flow on a full link, with and without MPLS
│   ├── test_telemetry.py         # Measured throughput against known traffic
│   └── traffic.py                # UDP generator measuring loss and delay
└── topology/
    ├── fat_tree.py               # Fat-Tree network only
    ├── link_capacity.py          # Rate limit of the links between switches
    └── fat_tree_cloud.py         # Fat-Tree network with Docker replicas
```

## Requirements

- Linux with root access
- Python 3
- Open vSwitch
- [Mininet](http://mininet.org/)
- Docker and [Containernet](https://github.com/containernet/containernet), for the cloud topology
- Python packages: `os-ken`, `networkx` and `PyYAML`

Install the controller's packages in a virtual environment:

```bash
python3 -m venv .venv-osken
source .venv-osken/bin/activate
pip install "os-ken<4" networkx
```

The version limit matters: `os-ken` 4.0 removed the `osken-manager` command used below. With a later version, see [Start the controller with os-ken 4 or later](#start-the-controller-with-os-ken-4-or-later).

The cloud topology runs under `sudo`, outside that environment, so the Python used by root needs Containernet and PyYAML.

## Usage

Run every command from the repository root.

### 1. Start the controller

```bash
source .venv-osken/bin/activate
osken-manager --ofp-tcp-listen-port 6633 controller/sdn_controller.py
```

#### Start the controller with os-ken 4 or later

These versions have no `osken-manager`. This works with all of them:

```bash
python3 controller/run.py
```

### 2. Start a topology

In a second terminal, choose one of the following.

**Network only:**

```bash
sudo python3 topology/fat_tree.py
```

**Network with cloud replicas:**

```bash
docker build -t sdn-cloud-web:v2 cloud/
sudo python3 topology/fat_tree_cloud.py
```

The cloud topology connects to `127.0.0.1:6633` by default. To use another controller address:

```bash
sudo CONTROLLER_IP=192.168.1.10 CONTROLLER_PORT=6653 python3 topology/fat_tree_cloud.py
```

### 3. Test the network

Wait for the controller to log `[TOPOLOGY READY] Switches=20 | Links=32`. At startup, it ignores host traffic until every switch and link has been discovered. The message is triggered by incoming traffic, so if it does not appear, run a ping and try again.

Then, in the Mininet or Containernet CLI:

```text
h1 ping -c 3 h16
pingall
```

With the cloud topology running, query a replica:

```text
h2 curl http://10.0.0.101:8080/info
```

Type `exit` to stop the network. If a run ends badly, clean up with `sudo mn -c`.

## Telemetry

The controller requests the port counters of every switch each second and writes in `data/telemetry/`:

| File | Content |
|---|---|
| `latest/ports.csv` | One line per port and per second: throughput, packets per second, drops and errors |
| `latest/events.csv` | Links and switches lost or found, and recoveries |
| `state.json` | Current state of the network, replaced every second |

Each controller start creates a new dated directory, and `latest` points to the most recent one. Rates are seen from the switch: `rx` enters the port, `tx` leaves it. `ports.csv` grows by roughly 25 MB per hour, so delete old directories when they are no longer needed.

To follow one switch port live:

```bash
tail -F data/telemetry/latest/ports.csv | grep --line-buffered ",e1_1,3,"
```

Set `SDN_TELEMETRY_DIR` to write somewhere else. If the files cannot be written, telemetry stops and the network keeps working.

### Dashboard

With the controller running, open another terminal:

```bash
python3 controller/monitoring/dashboard.py
```

It needs neither root access nor `os-ken`, and refreshes every second. Press Ctrl+C to quit. Use `--once` to print the current state a single time, and `--links N` to change how many links are listed.

Without a configured capacity, bars compare links with each other: the longest one is the busiest link, not a full link. With one, link bars show the share of the capacity in use.

To generate visible traffic from the Mininet CLI, at 8 Mb/s for 60 seconds:

```text
h16 timeout 70 python3 tests/test_telemetry.py receive &
h1 python3 tests/test_telemetry.py send 10.0.0.16 8 60 32 > /dev/null &
```

The last number is the number of flows sharing the 8 Mb/s. With 32, all core switches are used; with 1, only one is.

### Web dashboard

`docker compose up -d dashboard` starts it on <http://localhost:8050>. The *Source* menu replays any run recorded in `data/telemetry/`, even without the network. To run it without Docker, install PyYAML and start `python3 dashboard/server.py`.

The [online version](https://sdn-cloud-intelligent.vercel.app) is a copy without a server. `python3 dashboard/build_static.py` writes the pages and the recordings of `data/campaign/` as plain files in `site/`, and `vercel.json` tells Vercel to do the same. After a change, publish it with `vercel deploy --prod`.

## Automated tests

Stop the controller and Mininet first, then run:

```bash
sudo python3 tests/test_arp.py --python .venv-osken/bin/python
sudo python3 tests/test_failures.py --python .venv-osken/bin/python
sudo python3 tests/test_telemetry.py --python .venv-osken/bin/python
sudo python3 tests/test_ecmp.py --python .venv-osken/bin/python
sudo python3 tests/test_congestion.py --python .venv-osken/bin/python
sudo python3 tests/test_prediction.py --python .venv-osken/bin/python
sudo python3 tests/test_qos.py --python .venv-osken/bin/python
sudo python3 tests/test_comparison.py --python .venv-osken/bin/python
```

Each script starts the controller and the Fat-Tree network, runs the checks and stops everything. `--python` is the Python that has `os-ken` installed, `~/sdn-env/bin/python` by default.

`test_arp.py` checks `pingall`, an IP taken over by another host, a disconnected host port, a moved host, gratuitous ARP and duplicate address detection. Expected result: `Reussis : 7/7`.

`test_failures.py` pings from `h1` to `h16` while it cuts a link, silently drops the packets of a link, and stops a core switch. It also stops and restarts edge switch `e1_1`. It prints how long each interruption lasted.

`test_telemetry.py` sends UDP traffic at a known rate from `h1` to `h16`, and checks that the controller measures the same rate at the source, in the core and at the destination. It also checks that a link failure is recorded.

`test_ecmp.py` checks that 32 flows use the four core switches, that a single flow uses only one, and that the traffic moves to the remaining core switches when a link fails.

`test_congestion.py` sends two large flows that share the same 10 Mb/s path, first without rerouting, then with it, and compares throughput, loss and delay. `test_prediction.py` needs a trained model. It makes the traffic of four host pairs rise quickly, first with detection only, then with prediction, and compares the lost packets.

`test_cloud.py` deploys the two replicas behind Nginx, then freezes one of them while requests are sent. `test_safeguards.py` checks the rerouting safeguards in a few seconds, without Mininet or root access.

`test_qos.py` sends a small priority flow and two large flows on the same full link, without QoS then with it. It also reads the MPLS rules in the switches and cuts a link of the labelled path.

`./run_comparison.sh --name NAME` runs the full comparison again: six scenarios, three strategies and ten runs each, in about 5 hours. Our 180 runs are in `data/campaign/final/`, and the dashboard shows and replays them. `test_comparison.py` is a shorter version. It replays the same traffic with four strategies: single path (`SDN_ECMP=0`), ECMP, ECMP with detection, and ECMP with prediction. It compares throughput, loss, delay and recovery time after a link failure, and takes about 10 minutes.

If it reports that a controller or Mininet is still running, close them and run `sudo mn -c`.

## Cloud application

Each replica listens on port 8080.

| Endpoint | Response |
|---|---|
| `/` or `/info` | Instance name, pod, request count and uptime |
| `/health` | Health status, instance name and pod |

Every response includes an `X-Replica` header naming the instance that answered.

### Health checks

The orchestrator probes `/health` on each replica from `h1`, waiting 5 seconds between rounds. A replica that fails is removed from `cloud/registry.json`, and is added back once it responds correctly again. The registry file is generated at runtime and is not committed.

### Adding a replica

Add an entry under `replicas` in `cloud/manifest.yaml`:

```yaml
- name: web3
  instance: web-3
  pod: pod-2
  ip: 10.0.0.103/24
  mac: "00:00:00:00:01:03"
  switch: e2_1
```

The name, IP and MAC must be unique, the IP must be in `10.0.0.0/24`, and the switch must be an edge switch.

## Current limitations

- A failure deletes every path rule, so flows that did not use the failed link are also recomputed.
- LLDP packets are only protected from congestion on links limited with `--capacity`.
- The prediction only knows the recent load of each link. It cannot announce a sudden jump, and some of its warnings are false: a flow may then be moved without need.
- Priority traffic is always sent first and its rate is not limited: too much of it would block the normal traffic. The controller trusts the DSCP mark set by the hosts.
- A single flow larger than a link cannot be split, so moving it does not help. Flows below 5 % of the capacity are never moved, so many small flows can still overload a link.
- ECMP spreads flows, not bytes: a single large flow uses one path, and two large flows may share the same one until congestion control separates them. Each new connection also goes through the controller once.
- Failed replicas are removed from the registry but not restarted.
- The controller expects exactly 20 switches and 32 inter-switch links, so other Fat-Tree sizes need code changes.
