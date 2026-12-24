# Evidence

Each result of the project, with the command that produces it, its full output and a screenshot of the dashboard. Everything was measured on 24 December 2026 in the lab container.

| Topic | Result | Section |
|---|---|---|
| Discovery and ARP | 7/7 | [1](#1-discovery-and-arp) |
| Failover | 17/17 | [2](#2-failover) |
| Congestion and rerouting | 12/12 | [3](#3-congestion-and-rerouting) |
| Prediction | 8/8 | [4](#4-prediction) |
| QoS with MPLS | 13/13 | [5](#5-qos-with-mpls) |
| Web application | 11/11 | [6](#6-web-application) |
| Comparison of the strategies | 19/19 | [7](#7-comparison-of-the-strategies) |
| ECMP | 10/10 | [8](#8-tests-without-a-screenshot) |
| Telemetry | 9/9 | [8](#8-tests-without-a-screenshot) |
| Rerouting safeguards | 14/14 | [8](#8-tests-without-a-screenshot) |

**How to read the screenshots:** the black vertical line on the timeline marks the moment shown. Sections 5 and 6 were taken from the live view just after the test, the others from the replay of the recorded run.

In the outputs, the line "Unable to contact the remote controller" can be ignored. Mininet makes this check with `telnet`, which is not installed. The switches do connect, as the next lines show.

## 1. Discovery and ARP

The controller found the 20 switches, the 32 links and the 16 hosts by itself. Every host can reach all the others, with 0 % loss.

**Command:** `docker compose exec lab tests/run_all.sh arp`  
**Full output:** [arp.txt](evidence/logs/arp.txt)

![Complete network: 20 switches, 32 links, 16 hosts](evidence/01-network-complete.png)
*Complete network: 20 switches, 32 links, 16 hosts*

## 2. Failover

| Failure | Interruption | New path after detection |
|---|---|---|
| Link cut | 0.1 s | about 100 ms |
| Silent failure | 6.5 s | about 100 ms |
| Core switch stopped | less than 0.1 s | 25 to 63 ms |
| Access switch stopped | its own hosts are isolated | 67 ms for the other hosts |

**Command:** `docker compose exec lab tests/run_all.sh failures`  
**Full output:** [failures.txt](evidence/logs/failures.txt)

![Link a1_1 – e1_1 cut: the port is reported down and the traffic is back](evidence/02-failover-link-cut.png)
*Link a1_1 – e1_1 cut: the port is reported down and the traffic is back*

![Silent failure of c4 – a1_2: found because LLDP no longer arrives](evidence/03-failover-silent-failure.png)
*Silent failure of c4 – a1_2: found because LLDP no longer arrives*

![Core switch c2 stopped: its four links are lost, the traffic uses another one](evidence/04-failover-core-switch.png)
*Core switch c2 stopped: its four links are lost, the traffic uses another one*

![Access switch e1_1 stopped: h1 and h2 are isolated, the others keep working](evidence/05-failover-access-switch.png)
*Access switch e1_1 stopped: h1 and h2 are isolated, the others keep working*

## 3. Congestion and rerouting

Two 6.5 Mb/s flows are placed by ECMP on the same 10 Mb/s path.

| | Received | Loss | Delay |
|---|---|---|---|
| Without rerouting | 10.0 Mb/s | 23.1 % | 44.4 ms |
| With rerouting | 13.0 Mb/s | 0 % | 0.5 ms |

**Command:** `docker compose exec lab tests/run_all.sh congestion`  
**Full output:** [congestion.txt](evidence/logs/congestion.txt)

![Without rerouting: the four links of the path stay full](evidence/06-congestion-without-rerouting.png)
*Without rerouting: the four links of the path stay full*

![With rerouting: one flow moved through c3, and the effect is verified, from 100 % to 65 %](evidence/08-congestion-with-rerouting.png)
*With rerouting: one flow moved through c3, and the effect is verified, from 100 % to 65 %*

## 4. Prediction

Four pairs of flows rise from 4 to 13 Mb/s in 4 s.

| | Packets lost | Loss | Seconds with loss |
|---|---|---|---|
| Reactive | 3186 | 2.89 % | 12 |
| Predictive | 973 | 0.88 % | 8 |

**This result changes from one run to the next.** The same test gave 385, 973 and 1664 packets lost with prediction, against 3100 to 3600 without. The test asks for at least half the losses, and the run at 1664 failed it. The controller measures each link once per second: when the load jumps over the warning zone between two measurements, nothing is announced. Only the full comparison, with ten runs per case, can give the real gain.

**Command:** `docker compose exec lab tests/run_all.sh prediction`  
**Full output:** [prediction.txt](evidence/logs/prediction.txt)

![The overload is announced, and a flow is moved in the same second](evidence/09-prediction.png)
*The overload is announced, and a flow is moved in the same second*

## 5. QoS with MPLS

A 1 Mb/s priority flow crosses a link saturated by 13 Mb/s of normal traffic.

| | Loss of the priority flow | Delay of the priority flow |
|---|---|---|
| Without QoS | 42.6 % | 42.4 ms |
| With QoS | 0 % | 2.0 ms |

The full output also contains the MPLS rules read in the five switches: `push_mpls` in the first one, `mpls_label` in the middle, `pop_mpls` in the last one. When a link of the path was cut, the flow was back after 100 ms.

**Command:** `docker compose exec lab tests/run_all.sh qos`  
**Full output:** [qos.txt](evidence/logs/qos.txt)

![In violet, the labelled path (label 16), along four links that are 100 % full](evidence/07-qos-mpls-path.png)
*In violet, the labelled path (label 16), along four links that are 100 % full*

## 6. Web application

The application of `web1` is frozen while its container keeps running. It leaves the registry after 7.6 s, and none of the 92 requests is lost.

**Command:** `docker compose exec lab tests/run_all.sh cloud`  
**Full output:** [cloud.txt](evidence/logs/cloud.txt)

![Both replicas answer, and Nginx shares the requests equally](evidence/10-cloud-two-replicas.png)
*Both replicas answer, and Nginx shares the requests equally*

![web1 no longer answers: it is removed, and web2 takes over](evidence/11-cloud-web1-down.png)
*web1 no longer answers: it is removed, and web2 takes over*

## 7. Comparison of the strategies

Same traffic for the four strategies: 8 hosts, 32 flows, 71.5 Mb/s in total.

| Strategy | Received | Loss | Mean delay | Flows moved |
|---|---|---|---|---|
| Single path | 35.3 Mb/s | 50.58 % | 75.6 ms | 0 |
| ECMP | 67.1 Mb/s | 6.16 % | 21.9 ms | 0 |
| ECMP and reactive | 68.8 Mb/s | 3.76 % | 15.1 ms | 14 |
| ECMP and predictive | 69.5 Mb/s | 2.71 % | 18.0 ms | 16 |

**Limits:** these figures date from before the last correction of the controller (step 5 of [progress.md](../progress.md)), and are averages of 3 draws, while the PDF asks for at least 10 runs. The predictive mode loses less, but it also had the longest single delay, 3.4 s.

**Command:** `docker compose exec lab tests/run_all.sh comparison`  
**Full output:** [comparison.txt](evidence/logs/comparison.txt)

![Predictive strategy under heavy load: overloads announced and congested links](evidence/12-comparison-predictive.png)
*Predictive strategy under heavy load: overloads announced and congested links*

## 8. Tests without a screenshot

These tests check numbers or rules, so their output is the evidence.

| Test | What it proves | Result | Output |
|---|---|---|---|
| ECMP | 32 flows use the four core switches, a single flow uses only one | 10/10 | [ecmp.txt](evidence/logs/ecmp.txt) |
| Telemetry | The controller measures the real rate, 8 Mb/s | 9/9 | [telemetry.txt](evidence/logs/telemetry.txt) |
| Safeguards | No decision on old measurements, one move at a time, saturation reported, return to reactive mode when the forecasts are wrong | 14/14 | [safeguards.txt](evidence/logs/safeguards.txt) |
