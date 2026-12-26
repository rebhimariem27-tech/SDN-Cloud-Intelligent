#!/usr/bin/env python3
"""Builds the public copy of the dashboard: plain files, without any server.

The live network needs the lab, so this copy only replays the recordings of the
full comparison (data/campaign/). Each answer of server.py that the pages use
is written once as a JSON file. Vercel runs this script, see vercel.json.

Usage: python3 dashboard/build_static.py [FOLDER]     (default: site)
       python3 -m http.server --directory site 8060
"""
import json
import os
import shutil
import sys
import time

# The recordings hold local times without a zone: those of the lab
ZONE = 'Africa/Tunis'
os.environ['TZ'] = ZONE
time.tzset()

import server  # noqa: E402  (reads the time zone)

TITLE = 'Réseau SDN fat-tree : 180 essais à rejouer'
ABOUT = ('Regardez les paquets traverser un réseau de 20 switches et comparez trois stratégies '
         'de routage : ECMP, réactif et prédictif. Projet ENIT.')


def write_json(folder, name, value):
    path = os.path.join(folder, 'api', name + '.json')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as file:
        json.dump(value, file, separators=(',', ':'))


def prepare_page(path):
    """Tells the page that it has no server, and describes it to search engines."""
    with open(path, encoding='utf-8') as file:
        page = file.read()
    for old, new in (
            ('<html lang="fr">', '<html lang="fr" data-replay data-zone="%s">' % ZONE),
            ('<link rel="icon"', '<meta name="description" content="%s">\n'
                                 '<meta property="og:title" content="%s">\n'
                                 '<meta property="og:description" content="%s">\n<link rel="icon"' % (ABOUT, TITLE, ABOUT))):
        if page.count(old) != 1:
            sys.exit('%s: "%s" expected once' % (path, old))
        page = page.replace(old, new)
    with open(path, 'w', encoding='utf-8') as file:
        file.write(page)


def main():
    folder = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(server.ROOT, 'site'))
    if os.path.isdir(folder) and os.listdir(folder) and not os.path.isfile(os.path.join(folder, 'comparaison.html')):
        sys.exit('%s holds other files, choose another folder' % folder)
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(server.STATIC, folder)
    for page in ('index.html', 'comparaison.html'):
        prepare_page(os.path.join(folder, page))

    runs = server.compared_runs()
    if not runs:
        sys.exit('No recording in data/campaign/')
    write_json(folder, 'runs', runs)
    for run in runs:
        write_json(folder, 'runs/' + run['id'], server.load_run(run['id']))
    campaigns = server.list_campaigns()
    write_json(folder, 'campaigns', campaigns)
    for name in campaigns:
        campaign = server.load_campaign(name)
        campaign['status'].pop('age', None)
        write_json(folder, 'campaigns/' + name, campaign)
    print('%d recordings written in %s' % (len(runs), folder))


if __name__ == '__main__':
    main()
