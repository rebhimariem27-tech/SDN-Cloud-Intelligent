# Progress

What was done, why, and with which commands. Screenshots and test outputs are in [docs/evidence.md](docs/evidence.md).

## Status

| Step | PDF milestone | Status |
|---|---|---|
| 1. Reproducible environment | J0 | **Done** |
| 2. Cloud part | J2 | **Done** |
| 3. Network and safeguards | J1, J3 | **Done** |
| 4. Prediction | J4 | **Done**, first model kept |
| 5. Full comparison | J5 | **Done**, 180 runs out of 180, results in git |
| 6. Web dashboard | extra | **Done**, with a results page for step 5 |
| 7. README, report, demo | end | README, [commands.md](commands.md), report and demo script done, video to record |

Two questions checked on 24 December 2026:
- **Failover: works.** 17/17 checks, see [Failover](#failover).
- **QoS with MPLS: done.** It was already coded, and it now passes 13/13 checks, see [QoS with MPLS](#qos-with-mpls).

## Commands to know

The complete list, scenario by scenario, is in [commands.md](commands.md).

Run them from `SDN-Cloud-Intelligent/`. Everything runs in containers, so nothing is installed on the machine. The Python packages are in a virtual environment inside each container (`/opt/venv`), already active.

| Command | What it does | Why |
|---|---|---|
| `docker compose build` | Builds the two images | Fixes every version once, so the project behaves the same on any machine |
| `docker compose up -d --wait` | Starts the lab and the dashboard | `-d` gives the terminal back, `--wait` returns only when Open vSwitch and Docker are ready |
| `docker compose exec lab bash` | Opens a terminal in the lab | Mininet needs root and network rights, which only this container has |
| `docker compose exec lab python3 controller/run.py` | Starts the controller | Start it first: the switches connect to it |
| `docker compose exec lab python3 topology/fat_tree.py --capacity 10` | Starts the network with 10 Mb/s links | Small links fill up easily, so congestion appears in the network and not in the processor |
| `docker compose exec lab python3 topology/fat_tree_cloud.py` | Starts the network with the web replicas and Nginx | Use it instead of the previous one to show the application |
| `docker compose exec lab tests/run_all.sh` | Runs all the network tests | Add names to run only some: `tests/run_all.sh failures qos` |
| `./run_comparison.sh --name live --seeds 1 --scenarios ramp --strategies predictive` | Plays one run with one strategy, to watch on the dashboard | Also `ecmp` or `reactive`, see [commands.md](commands.md#4-run-one-strategy-live) |
| `./run_comparison.sh --name NAME` | Runs the full comparison of step 5 again | Our results are already in git under the name `final` |
| `docker compose exec lab mn -c` | Cleans up a crashed network | Leftover switches prevent the next start |
| `docker compose down` | Stops everything | The measurements stay in `data/` |

For congestion control, the controller must know the link capacity:

```bash
docker compose exec -e SDN_LINK_CAPACITY=10 lab python3 controller/run.py
```

Dashboard: <http://localhost:8050>

## Step 1. Reproducible environment

**What:** one image with Open vSwitch 3.3, Containernet, os-ken 3.1.1, Docker and Nginx.

**Why:** the PDF asks for fixed versions before anything else. Without them, a test can fail because of the machine and not because of our code.

**Choices:**
- **A privileged lab container.** Mininet creates network interfaces, switches and queues. An ordinary container is not allowed to.
- **A Docker inside the lab.** The web replicas run there and never mix with the containers of the machine.
- **A virtual environment inside the container.** Ubuntu protects its own Python, and a venv keeps our package versions separate from it.
- **Open vSwitch is started without its own script.** That script also tries to load and remove kernel modules, and the kernel is shared with the machine.

**Baseline:** the tests were run on the code as it was in git, to know what worked before any change.

| Test | Result | Duration |
|---|---|---|
| ARP | 7/7 | 50 s |
| Failures | 17/17 | 101 s |
| QoS MPLS | 13/13 | 139 s |
| Telemetry | 9/9 | 60 s |
| ECMP | 10/10 | 95 s |
| Congestion | 12/12 | 154 s |
| Prediction | 8/8 | 204 s |
| Comparison | **failed, 3/5** | 335 s |

The comparison failed because of a real fault in the controller, corrected in [step 3](#step-3-network-and-safeguards).

One test had to be corrected: `test_failures.py` could not restart a switch, because Containernet closes the terminal of a stopped switch. The test now removes the switch from Open vSwitch directly. The controller was not at fault.

## Failover

**What is tested:** `h1` sends a ping to `h16` every 0.1 s while something breaks. The interruption is the longest gap between two answers.

```bash
docker compose exec lab tests/run_all.sh failures
```

| Failure | How the controller sees it | Interruption |
|---|---|---|
| Link cut | The switch reports the port as down | 0.1 s |
| Core switch stopped | Its OpenFlow connection closes | less than 0.1 s |
| Silent failure: the port stays up but loses everything | No LLDP packet for 4 cycles of 2 s | 6.5 s |
| Access switch stopped | Its OpenFlow connection closes | Its two hosts are isolated until it returns, the others keep working |

**How it works:** the controller removes the link from its graph, deletes the path rules, and computes a new path on the next packet of each flow. It took 25 to 106 ms after detection. When the link returns, LLDP finds it again and it is reused.

**Why the silent failure is slower:** nothing reports it, so only the absence of LLDP reveals it. A shorter delay would be faster, but a busy controller could then declare healthy links dead.

**Limit:** a host has a single access switch. No routing can replace it.

**Evidence:** [screenshots and output](docs/evidence.md#2-failover).

## QoS with MPLS

**What is tested:** a 1 Mb/s priority flow shares a 10 Mb/s link with 13 Mb/s of normal traffic.

```bash
docker compose exec lab tests/run_all.sh qos
```

| | Priority flow: loss | Priority flow: delay | Normal traffic: loss |
|---|---|---|---|
| Without QoS | 42.6 % | 42.4 ms | 27.3 % |
| With QoS | 0 % | 2.0 ms | 30.6 % |

**How it works:**
1. The host marks its packets DSCP 46, the usual mark for voice.
2. The first switch adds an MPLS label (`push_mpls`).
3. The next switches forward by reading the label only, and send these packets first.
4. The last switch removes the label (`pop_mpls`).

The rules were read in the five switches of the path to confirm each step. When a link of the path was cut, the priority flow was back after 100 ms.

**Evidence:** [screenshot and output](docs/evidence.md#5-qos-with-mpls).

**Price to pay:** the normal traffic loses a little more. QoS shares the shortage, it does not create bandwidth.

## Step 2. Cloud part

**What changed and why:**
- **Health checks no longer use the terminal of `h1`.** When `h1` was busy with another command, a healthy replica could be removed by mistake.
- **Nginx starts with the topology, in `h16`.** It existed, but nothing started it and its path only worked in a folder named `/workspace`.
- **Leftover containers are deleted at start.** The PDF asks that running the command again creates no duplicate.
- **The replica image is built automatically** if it is missing.

```bash
docker compose exec lab tests/run_all.sh cloud
```

**Result:** 11/11. The application of `web1` was frozen while its container kept running:

| Measure | Value |
|---|---|
| Requests shared between the replicas | 15 and 15 |
| Time to remove `web1` from the registry | 7.6 s |
| Requests lost during the failure | 0 out of 92 |
| Slowest request during the failure | 5.1 s, while Nginx was waiting for `web1` |

**Evidence:** [screenshots and output](docs/evidence.md#6-web-application).

## Step 3. Network and safeguards

**What changed and why**, all requested by the PDF:
- **Old measurements are ignored.** If a switch stops answering, its links looked empty and attracted traffic.
- **The graph has a version number.** A move prepared before a failure is rejected after it.
- **Each move is checked.** The controller compares the load before and after, and logs `VERIFIED` or `NO_EFFECT`.
- **Saturation is reported** when no path has room. Rerouting does not create bandwidth.
- **Packets lost in the queues are measured** each second for every link. OpenFlow does not count them, so the controller reads them from `tc`.
- **The controller goes back to reactive mode** when fewer than 30 % of the last overload warnings were right, and uses the forecasts again above 50 %.
- **Links can have a delay, and host links a limit** (`--delay`, `--access`). The incast scenario needs this limit, because the last link must be the one that fills up.

```bash
docker compose exec lab python3 tests/test_safeguards.py
```

This test takes a few seconds: it gives invented measurements to the real module, without Mininet. Result: 14/14.

**Controller overload, found by the comparison test.** When 32 flows started together, every packet received before the rules were active made the controller compute the path again. It handled only about 100 packets per second, so it read LLDP too late and declared healthy links down. That deleted all the rules and made things worse. A flow is now handled once, and its next packets are passed on immediately.

```bash
docker compose exec lab tests/run_all.sh comparison
```

| Strategy | Loss before | Loss after | Mean delay after | Flows moved |
|---|---|---|---|---|
| Single path | 89.9 % | 50.6 % | 75.6 ms | 0 |
| ECMP | 88.8 % | 6.2 % | 21.9 ms | 0 |
| ECMP and reactive | not reached | 3.8 % | 15.1 ms | 14 |
| ECMP and predictive | not reached | 2.7 % | 18.0 ms | 16 |

These figures come from 3 draws only, before the second correction described in step 5. Step 5 replaces them, with 10 runs per case.

**Evidence:** [congestion](docs/evidence.md#3-congestion-and-rerouting), [comparison](docs/evidence.md#7-comparison-of-the-strategies).

**All tests on the final code, 24 December 2026:** ARP 7/7, failures 17/17, telemetry 9/9, ECMP 10/10, congestion 12/12, prediction 8/8, QoS 13/13, cloud 11/11, safeguards 14/14. The comparison passed 19/19 before the last correction of the controller, and is replaced by the full one of step 5.

## Step 4. Prediction

**What:** the existing model is kept, without new training.

**Why:** it already helps. With prediction, the test lost 973 packets instead of 3186.

```bash
docker compose exec lab tests/run_all.sh prediction
```

**This gain varies:** three identical tests lost 385, 973 and 1664 packets with prediction, and the last one failed because the test asks for at least half the losses. The controller measures once per second, so a fast rise can jump over the warning zone. The ten runs per case of [step 5](#step-5-full-comparison) give a fair figure.

**Limit to state in the report:** the model was trained on a single 150 s recording. It announced 47 % of the overloads of its test data, and 57 % of its alerts were right.

**Evidence:** [screenshot and output](docs/evidence.md#4-prediction).

## Step 5. Full comparison

**What:** `run_comparison.sh` plays the six scenarios of the PDF with the three strategies, ten times each. That is 180 runs. They took 4 h 25 on 24 December 2026, and none failed.

**Results: share of the packets lost, median of ten runs**

| Scenario | ECMP | Reactive | Predictive | Predictive against reactive |
|---|---|---|---|---|
| Low load | 0.00 % | 0.00 % | 0.00 % | no difference |
| Large flows | 14.42 % | 7.22 % | 8.01 % | 5 wins each |
| **Gradual rise** | 4.62 % | 1.72 % | **1.03 %** | **better in 9 runs out of 10** |
| Sudden rise | 6.49 % | 3.75 % | 3.36 % | 5 wins each |
| Incast | 29.40 % | 29.61 % | 29.41 % | no difference: 28.6 % is the minimum possible |
| Failures | 0.59 % | 0.66 % | 0.56 % | no clear difference |

**What it means:**
- **Rerouting works.** With large flows and with both rises, reactive and predictive beat ECMP in ten runs out of ten.
- **Prediction helps only when the load rises gradually**, with 40 % fewer losses than reactive. When the load jumps, nothing announces it.
- **The controller sees this by itself.** It suspended the prediction in all 20 runs with large flows or a sudden rise, because too many warnings were wrong, and never in the other scenarios.
- **It has a cost.** Rerouting doubles the work of the controller (24 % to about 50 % of a core during the rises), and the web application is slower: 97 ms with ECMP, 137 ms with prediction during the gradual rise.

**One run was replayed:** `ramp-reactive-2026`. Another program was using the disk while it was measured (6.78 % lost, 3.61 % once replayed). The conclusions are the same with either value. No healthy link was declared down in the 180 runs.

**See them:** <http://localhost:8050/comparaison.html>. Click a dot to replay its run on the map, with the timeline. Everything is in git, so a clone shows it without running anything.

**How the comparison stays fair:**
- Each run starts a new controller and a new network.
- The three strategies receive the same traffic, and take turns, so a slow drift of the PC does not favour one of them.
- A lost web request counts as its full waiting time, so failures do not make a strategy look faster.
- Results of two computers, or of two versions of the code, cannot be mixed: the program refuses.

```bash
./run_comparison.sh --name second
./run_comparison.sh --import comparison-second-DATE.tar.gz
```

The first command runs everything again under another name, and packs the results into one file. The second, on another PC, adds them to the dashboard.

**Trial, 24 December 2026:** 18 runs out of 18 succeeded, one per case, in 27 minutes. It showed two faults, now corrected: the script did not notice the end of the runs, and a lost file transfer counted less than a very slow one. One run per case is not enough to compare the strategies, so its figures are not used.

**Evidence:** [results and replays](docs/evidence.md#7-comparison-of-the-strategies).

**Second controller overload, found while preparing it.** With the web application and 40 Mb/s of traffic, 43 % of the packets were lost although the links were only 36 % full. Each switch of a new path asked the controller the same question again, and nothing limited these requests. Now a path is computed once for all its switches, and each switch can send at most 100 unknown packets per second, with an OpenFlow meter. LLDP is not limited.

| Same run, ECMP only | Before | After |
|---|---|---|
| Packets lost | 43.3 % | 1.1 % |
| Healthy links declared down | 18 | 0 |
| Controller processor | 85 % | 28 % |

## Step 6. Web dashboard

**What:** <http://localhost:8050> shows the live network. The interface is in French, like the terminal dashboard and the PDF.

- **Figures above the map:** switches, links, traffic, highest load, packets lost per second.
- **Network map:** each switch shows its ports, lit by the traffic of their cable. The thickness and colour of each link give its load, in each direction. Red means congestion, amber an expected overload, dashes a cut link.
- **Load of the 32 links over time:** one line per link, to see at a glance how the load is spread.
- **Comparison page:** one panel per scenario and one dot per run, so the spread is visible.
- **Timeline:** drag it to see the network at any earlier moment, for example just before a failure.
- **Recordings:** every past run, and each of the 180 runs of the comparison, can be replayed from the *Source* menu, even when the lab is stopped. Useful if a live demo fails.
- **From a result to its run:** a dot of the comparison page opens the recording of that run.
- **Live runs:** the same page follows a test while it runs, with ECMP, reactive or predictive alone.
- **Controller log, busiest links, web replicas, MPLS and moved flows.** Click a flow to see its path on the map.

**Why a separate container:** it only reads the measurements, without any privilege. If it stops, the network does not notice.

```bash
docker compose up -d dashboard
docker compose logs dashboard
```

The first command starts it, the second shows its messages if the page does not open.

![Dashboard replaying a congestion](docs/evidence/13-comparison-replay.png)

## What each file is for

**Environment**

| File | Role in the project |
|---|---|
| `compose.yaml` | Describes the two containers: lab and dashboard |
| `docker/Dockerfile`, `docker/entrypoint.sh` | Lab image, and what it starts: Open vSwitch and Docker |
| `docker/dashboard.Dockerfile` | Dashboard image |
| `requirements.txt` | Fixed versions of the Python packages |

**Controller: the brain of the network**

| File | Role in the project |
|---|---|
| `controller/run.py` | Starts the controller |
| `controller/sdn_controller.py` | Main program: receives the OpenFlow events and calls the modules below |
| `controller/settings.py` | Reads the link capacity, shared by several modules |
| `controller/discovery/lldp_discovery.py` | Finds the links between switches |
| `controller/discovery/host_discovery.py` | Finds where each host is connected |
| `controller/topology/network_graph.py` | Keeps the network as a graph, used to compute paths |
| `controller/routing/arp_handler.py` | Answers "who has this IP?" without causing a broadcast storm |
| `controller/routing/packet_forwarding.py` | Chooses the paths (ECMP), installs the rules, handles MPLS |
| `controller/routing/congestion.py` | Detects overloaded links and moves flows |
| `controller/routing/prediction.py` | Announces overloads with the trained model |
| `controller/monitoring/telemetry.py` | Measures every port each second and records it |
| `controller/monitoring/queues.py` | Reads the packets lost in the queues of the links |
| `controller/monitoring/dashboard.py` | Terminal dashboard, a fallback for the web one |

**Network**

| File | Role in the project |
|---|---|
| `topology/fat_tree.py` | Creates the data centre: 20 switches, 16 hosts |
| `topology/fat_tree_cloud.py` | Same network, with the web replicas and Nginx |
| `topology/link_capacity.py` | Sets link capacity, delay and priority queues |

**Cloud application**

| File | Role in the project |
|---|---|
| `cloud/manifest.yaml` | Says which replicas to deploy, and where |
| `cloud/orchestrator.py` | Deploys them and checks their health |
| `cloud/service_registry.py` | List of the replicas that answer |
| `cloud/app.py`, `cloud/Dockerfile` | The small web application and its image |
| `cloud/nginx/nginx_registry.py` | Shares the requests between healthy replicas |
| `cloud/nginx/nginx.conf` | First fixed configuration, no longer used |

**Prediction**

| File | Role in the project |
|---|---|
| `prediction/collect.py` | Records varied traffic to learn from |
| `prediction/train.py` | Trains the model and compares it with simpler methods |
| `prediction/model.json` | The trained model, read by the controller |

**Web dashboard**

| File | Role in the project |
|---|---|
| `dashboard/server.py` | Reads the measurements and sends them to the page |
| `dashboard/static/index.html` and `app.js`, `map.js`, `charts.js`, `format.js`, `style.css` | The network page: map, charts, texts and style |
| `dashboard/static/comparaison.html`, `.js`, `.css` | The page with the results of the full comparison |

**Tests:** each one proves a requirement of the PDF.

| File | What it proves |
|---|---|
| `tests/run_all.sh` | Runs the network tests and keeps their logs |
| `tests/test_arp.py` | All hosts can talk, without loops |
| `tests/test_ecmp.py` | Flows are spread over the four core switches |
| `tests/test_telemetry.py` | Measured rates match the real ones |
| `tests/test_failures.py` | The network survives failures |
| `tests/test_congestion.py` | Moving a flow removes the losses |
| `tests/test_prediction.py` | Predicting loses fewer packets than reacting |
| `tests/test_qos.py` | Priority traffic is protected on a full link |
| `tests/test_cloud.py` | Replicas are deployed, balanced and removed when they fail |
| `tests/test_safeguards.py` | Rerouting stays under control |
| `tests/test_comparison.py` | Compares the routing strategies |
| `tests/traffic.py` | Generates the traffic and measures loss and delay |

**Full comparison**

| File | Role in the project |
|---|---|
| `run_comparison.sh` | Single command to run the comparison on any PC, pack the results and import them |
| `experiments/campaign.py` | Plays the 180 runs and measures each one |
| `experiments/load.py` | Web requests, file transfers and probe used by these runs |

**Documents**

| File | Role in the project |
|---|---|
| `README.md` | Presents the project and explains how to use it |
| `commands.md` | All the commands, for someone who has just cloned the project |
| `progress.md` | This file: what was done and why |
| `docs/evidence.md`, `docs/evidence/` | Proof of each result: screenshots and test outputs |

**Results**, created when running and not saved in git: `data/telemetry/` (measurements) and `data/tests/` (test logs). Only `data/campaign/final/` is in git: the results of the 180 runs and their recordings.

## Next

1. **Read the report again** before handing it in.
2. **Record the demo video.**

Still to confirm: the deadline, and that the supervisor accepts Containernet and os-ken.
