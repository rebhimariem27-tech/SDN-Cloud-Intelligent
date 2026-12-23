# SDN Cloud Intelligent

Réseau de centre de données Fat-Tree (k=4) émulé avec Mininet et piloté par un contrôleur SDN os-ken en OpenFlow 1.3. Le contrôleur découvre la topologie et les hôtes, répond au trafic ARP et installe les chemins IPv4.

Projet réalisé à l'ENIT.

## Architecture

```
              Core (4)            c1   c2   c3   c4
                                        |
   Pods 1 à 4 Agrégation (8)      a1_1 a1_2  ...  a4_1 a4_2
                                        |
              Edge (8)            e1_1 e1_2  ...  e4_1 e4_2
                                        |
              Hôtes (16)          h1 h2 h3 h4  ...  h15 h16
```

20 switches Open vSwitch, 16 hôtes (`10.0.0.1` à `10.0.0.16`) et 48 liens, dont 32 entre switches.

| Dossier | Contenu |
|---|---|
| `topology/` | Topologie Fat-Tree Mininet |
| `controller/sdn_controller.py` | Contrôleur : reçoit les événements OpenFlow et appelle les modules |
| `controller/discovery/` | Découverte des liens (LLDP) et des hôtes (ARP/IPv4) |
| `controller/topology/` | Graphe du réseau (NetworkX) |
| `controller/routing/` | Traitement ARP et routage IPv4 par plus court chemin |
| `cloud/` | Application HTTP de démonstration, pas encore reliée au réseau |
| `tests/` | Test de bout en bout dans Mininet |

## Installation

Environnement utilisé : Linux, Python 3.10, Mininet 2.3.0, Open vSwitch 2.17.

```bash
sudo apt install mininet openvswitch-switch python3-venv
python3 -m venv ~/sdn-env
~/sdn-env/bin/pip install os_ken==5.0.0 networkx==3.4.2
```

Mininet utilise le Python du système, le contrôleur celui de `~/sdn-env`.

## Lancement

Toutes les commandes se lancent depuis la racine du dépôt.

**Terminal 1, le contrôleur.** os-ken 5 ne fournit plus la commande `osken-manager`, on le démarre donc depuis Python :

```bash
~/sdn-env/bin/python -c '
import logging, signal
from os_ken import cfg
from os_ken.base.app_manager import AppManager
from os_ken.controller import controller
signal.signal(signal.SIGINT, signal.SIG_DFL)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
cfg.CONF([], project="os_ken")
AppManager.run_apps(["controller.sdn_controller"])
'
```

**Terminal 2, le réseau :**

```bash
sudo python3 topology/fat_tree.py
```

Attendez `Switches=20 | Inter-switch links=32` dans le terminal 1 : avant cela, le contrôleur ignore le trafic des hôtes. Puis, dans Mininet :

```
mininet> pingall
```

Résultat attendu : `0% dropped (240/240 received)`.

Pour arrêter : `exit` dans Mininet, puis Ctrl+C dans le terminal 1.

## Tests

Fermez d'abord le contrôleur et Mininet, puis lancez :

```bash
sudo python3 tests/test_arp.py
```

Le script démarre lui-même le contrôleur et le réseau, puis arrête tout. Si l'environnement virtuel n'est pas dans `~/sdn-env`, ajoutez `--python /chemin/vers/bin/python`.

| Test | Ce qui est vérifié |
|---|---|
| `pingall` | Tous les hôtes se joignent |
| IP reprise | Une IP qui change d'hôte reste joignable |
| Port coupé | La demande ARP est rediffusée, et l'hôte est de nouveau joignable une fois rebranché |
| Hôte déplacé | Les anciennes règles sont supprimées et le trafic suit l'hôte |
| ARP gratuit | L'annonce d'un hôte parvient aux autres |
| Adresse en double | L'hôte qui teste une adresse déjà prise reçoit une réponse |

Résultat attendu : `Reussis : 7/7`.

## Dépannage

| Symptôme | Solution |
|---|---|
| Plus de 20 switches, ou message « encore actif » | Fermer le contrôleur et Mininet, puis `sudo mn -c` |
| `Address already in use` | Un contrôleur tourne déjà : `ss -ltnp \| grep -E '6633\|6653'` |
| `No module named 'controller'` | Se placer à la racine du dépôt |

## Avancement

- [x] Topologie Fat-Tree et découverte automatique
- [x] ARP et routage IPv4
- [x] Hôtes déplacés et adresses IP réattribuées
- [ ] Pannes de liens et de switches
- [ ] Répartition du trafic sur les 4 switches core
- [ ] Mesure du trafic et détection de congestion
- [ ] Déploiement de l'application cloud sur le réseau
- [ ] Prédiction de la congestion

### Limites actuelles

- Si un lien entre switches tombe, le trafic continue d'y être envoyé.
- Si un switch se déconnecte, le contrôleur ignore tout nouveau trafic jusqu'à son retour.
- Le trafic entre pods passe toujours par le même switch core.
