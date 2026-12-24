# Commands

Everything to run the project after cloning it: the network, the dashboard, the scenarios and the tests. All commands start from the root of the repository.

- [1. Install](#1-install)
- [2. Start the network](#2-start-the-network)
- [3. Open the dashboard](#3-open-the-dashboard)
- [4. Play the scenarios by hand](#4-play-the-scenarios-by-hand)
- [5. Run the tests](#5-run-the-tests)
- [6. Run the full comparison](#6-run-the-full-comparison)
- [7. Stop and clean](#7-stop-and-clean)
- [8. If something goes wrong](#8-if-something-goes-wrong)

## 1. Install

You need Linux, Git and Docker with Compose. Nothing else is installed on your machine: Mininet, Open vSwitch, Nginx and the Python environment are in the containers.

```bash
git clone https://github.com/rebhimariem27-tech/SDN-Cloud-Intelligent.git
cd SDN-Cloud-Intelligent
docker compose up -d --build --wait
```

The first build downloads the images and takes several minutes. Check that both containers run:

```bash
docker compose ps        # lab must be "healthy", dashboard must be "Up"
```

| Container | Role |
|---|---|
| `lab` | The emulated data center: switches, hosts, controller and tests |
| `dashboard` | The web page. It only reads the measurements |

## 2. Start the network

Use two terminals, and start the controller first.

**Terminal 1, the controller:**

```bash
docker compose exec -e SDN_LINK_CAPACITY=10 lab python3 controller/run.py
```

**Terminal 2, the 20 switches, the 16 hosts, the 2 web replicas and Nginx:**

```bash
docker compose exec lab python3 topology/fat_tree_cloud.py --capacity 10
```

Terminal 2 ends on the prompt `containernet>`. Commands for the hosts are typed there. Check that everything communicates:

```text
pingall
```

The first `pingall` can lose a few packets while the controller discovers the links. Run it again: it must show `0% dropped`.

The capacity, 10 Mb/s, must be the same in both terminals. Without it, the links have no limit, so there is no congestion, no prediction and no QoS.

**Choose the strategy** by adding options to the controller command:

| Strategy | Command in terminal 1 |
|---|---|
| Predictive, the default | `docker compose exec -e SDN_LINK_CAPACITY=10 lab python3 controller/run.py` |
| Reactive | `docker compose exec -e SDN_LINK_CAPACITY=10 -e SDN_PREDICT=0 lab python3 controller/run.py` |
| ECMP only | `docker compose exec -e SDN_LINK_CAPACITY=10 -e SDN_PREDICT=0 -e SDN_REROUTE=0 lab python3 controller/run.py` |

## 3. Open the dashboard

It is already running since step 1: open <http://localhost:8050>.

| To do this | Do that |
|---|---|
| Follow the network live | Leave *Source* on *Réseau en direct* |
| Replay a past run, even with the network off | Choose it in *Source*, then press *Lecture* |
| See one moment | Drag the cursor on the timeline |
| See one link | Click it on the map |
| See the path of a priority or moved flow | Click it in *Chemins imposés par le contrôleur* |

On a new clone, the list of past runs is empty until you start the network or a test.

There is also a version for the terminal:

```bash
docker compose exec lab python3 controller/monitoring/dashboard.py
```

## 4. Play the scenarios by hand

The network of step 2 must be running. Keep the dashboard open to watch. The lines marked `text` are typed at the `containernet>` prompt, in terminal 2.

### Failover: cut a link

```text
h1 ping -c 3 h16
link e1_1 a1_1 down
h1 ping -c 3 h16
link e1_1 a1_1 up
```

**Expected:** the link turns red on the map, and the second ping still works by another path.

### Congestion: two large flows on the same path

```text
h16 python3 tests/traffic.py receive 40 > /tmp/received.txt &
h1 python3 tests/traffic.py send 10.0.0.16 30 6.5 21000 21007 > /tmp/sent.txt &
```

These two source ports are placed by ECMP on the same path: 13 Mb/s on links of 10. **Expected:** the path turns red, then one of the flows moves to another path and the red disappears. With the ECMP only strategy, it stays red for 30 seconds.

### QoS: a priority flow on a full link

Type these lines one after the other, without waiting:

```text
h16 python3 tests/traffic.py receive 40 > /tmp/received.txt &
h1 python3 tests/traffic.py send 10.0.0.16 30 6.5 21000 21007 > /tmp/sent.txt &
h1 python3 tests/traffic.py send 10.0.0.16 30 1 21009 --dscp 46 > /tmp/priority.txt &
```

**Expected:** the log shows *Chemin MPLS* with the label of the flow. Click the flow in *Chemins imposés par le contrôleur* to see its path in violet.

The log can also show *Prédiction suspendue*: after too many false warnings, the controller goes back to reactive mode, and uses the forecasts again when they become right.

### Web application: load balancing, then a frozen replica

```text
h2 curl -s http://10.0.0.16:8088/info
h2 curl -s http://10.0.0.16:8088/info
```

**Expected:** `web-1` and `web-2` answer in turn. Now freeze the first one, from a third terminal:

```bash
docker compose exec lab docker pause mn.web1
```

**Expected:** after about 10 seconds, the dashboard shows that `web1` no longer answers, and only `web-2` answers the requests. To bring it back:

```bash
docker compose exec lab docker unpause mn.web1
```

## 5. Run the tests

Stop the network first (type `exit` in terminal 2, then Ctrl+C in terminal 1). Each test starts its own controller and network, and stops them at the end.

```bash
docker compose exec lab tests/run_all.sh                    # all the network tests, about 30 minutes
docker compose exec lab tests/run_all.sh failures qos       # only some of them
docker compose exec lab python3 tests/test_safeguards.py    # rerouting rules, a few seconds
```

| Name | What it checks | Duration |
|---|---|---|
| `arp` | Discovery of the network, hosts that move or change address | 1 min |
| `failures` | Link cut, silent failure, switches stopped | 2 min |
| `telemetry` | The measured rate is the real one | 1 min |
| `ecmp` | The flows are spread over the four core switches | 2 min |
| `congestion` | Same overload without, then with rerouting | 3 min |
| `prediction` | Reactive against predictive | 4 min |
| `qos` | Priority flow with and without MPLS | 3 min |
| `cloud` | Two replicas behind Nginx, one is frozen | 2 min |
| `comparison` | Four strategies, short version of step 6 | 12 min |

A test that succeeds ends with `PASS`. The details are in `data/tests/<date>/`, and the results already obtained are in [docs/evidence.md](docs/evidence.md).

## 6. Run the full comparison

Six scenarios, three strategies, ten runs each: 180 runs, about 5 hours. It can run on another PC: Linux, Docker and the project folder are enough.

**On the PC that measures:**

```bash
./run_comparison.sh --name essai --seeds 1     # to try first: 18 runs, about 30 minutes
./run_comparison.sh                            # the real one: 180 runs
```

- It starts the container, shows the progress, and ends with a file `comparison-final-<date>.tar.gz`.
- Closing the terminal does not stop it. Start the same command again to see the progress, or to continue after an interruption.
- Stop your own network first (step 7), keep the PC plugged in, and do not use it meanwhile. Close the dashboard page too: all of this changes the measurements.

**On your PC**, to see the results of the other one, copy the file into the project folder, then:

```bash
./run_comparison.sh --import comparison-final-<date>.tar.gz
```

Open <http://localhost:8050/comparaison.html>. The *Comparaison* button of the dashboard leads to the same page.

| Scenario | Traffic |
|---|---|
| `low` | Light load, to measure the cost of the solution |
| `elephants` | Large flows that ECMP can put on the same path |
| `ramp` | Load that rises in 12 seconds |
| `step` | Same load, reached at once |
| `incast` | Eight hosts send to a single one |
| `failure` | A link is cut, then a web replica is frozen |

The measurements are written in `data/campaign/final/runs/`, one file per run.

## 7. Stop and clean

```text
exit
```

`exit`, at the `containernet>` prompt, stops the network. Then press Ctrl+C in terminal 1 to stop the controller, and:

```bash
docker compose down              # stops both containers, keeps the measurements
docker compose down -v           # also deletes the web images built in the lab
sudo rm -rf data                 # deletes all the measurements and past runs
```

## 8. If something goes wrong

| Problem | Solution |
|---|---|
| "Un controleur ou un Mininet est encore actif" | Stop terminals 1 and 2, then `docker compose exec lab mn -c` |
| The network stopped badly | `docker compose exec lab mn -c`, or `docker compose restart lab` |
| "Unable to contact the remote controller" | Harmless in the tests. By hand, check that terminal 1 is running |
| The dashboard shows *En attente du réseau* | Start the controller, then the network (step 2) |
| Port 8050 is already used | In `compose.yaml`, replace `127.0.0.1:8050:8050` with `127.0.0.1:8051:8050` |
| The `lab` container does not become healthy | `docker compose logs lab` |
| Measurements at the wrong hour | `TZ=Europe/Paris docker compose up -d`, with your time zone |
