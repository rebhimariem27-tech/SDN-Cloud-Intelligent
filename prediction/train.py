#!/usr/bin/env python3
"""Entraine la prevision de surcharge des liens avec scikit-learn.

Le modele recoit les dernieres mesures d'un lien, une par seconde, et donne
la probabilite qu'il soit surcharge dans les secondes qui suivent. Il est evalue sur la fin de
l'enregistrement, qu'il n'a pas vue pendant l'entrainement.

Usage : python prediction/train.py [data/training/ports.csv] [--capacity 10]
Resultat : prediction/model.json
"""
import argparse
import csv
import json
import os
import re
from datetime import datetime

import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WINDOW = 6        # mesures utilisees
HORIZON = 5       # secondes a l'avance
OVERLOAD = 0.8   # seuil de congestion du controleur
TEST_SHARE = 0.3


def read_loads(path, capacity):
    """{lien: [(instant, charge)]} pour les ports entre switches."""
    links = {}
    with open(path, newline='', encoding='utf-8') as file:
        for row in csv.DictReader(file):
            if re.match(r'[ace]\d', row['peer']):
                links.setdefault((row['switch'], row['port']), []).append((
                    datetime.fromisoformat(row['time']).timestamp(),
                    float(row['tx_mbps']) / capacity))
    return links


def windows(links):
    """Fenetres completes : instant, mesures, et surcharge a venir ou non.

    Seuls comptent les liens actifs et pas encore surcharges : ce sont les
    seuls cas ou une prevision est utile.
    """
    moments, inputs, targets = [], [], []
    size = WINDOW + HORIZON
    for series in links.values():
        for i in range(len(series) - size + 1):
            part = series[i:i + size]
            # Ignorer les trous dans les mesures
            if abs(part[-1][0] - part[0][0] - (size - 1)) > 0.5:
                continue
            loads = [load for _, load in part]
            if max(loads[:WINDOW]) < 0.05 or loads[WINDOW - 1] >= OVERLOAD:
                continue
            moments.append(part[WINDOW - 1][0])
            inputs.append(loads[:WINDOW])
            targets.append(max(loads[WINDOW:]) >= OVERLOAD)
    return np.array(moments), np.array(inputs), np.array(targets)


def trend(inputs):
    """Charge maximale si la droite des dernieres mesures se prolonge."""
    slope, level = np.polyfit(np.arange(WINDOW), inputs.T, 1)
    return level + slope * (WINDOW - 1 + HORIZON)


def f1(alerts, real):
    return 2 * (alerts & real).sum() / max(alerts.sum() + real.sum(), 1)


def score(name, alerts, real):
    good = int((alerts & real).sum())
    result = {
        'overloads_announced': round(good / max(int(real.sum()), 1), 3),
        'correct_alerts': round(good / max(int(alerts.sum()), 1), 3),
        'f1': round(float(f1(alerts, real)), 3),
    }
    print('%-24s %10.0f %% %13.0f %% %8.2f' % (
        name, 100 * result['overloads_announced'], 100 * result['correct_alerts'], result['f1']))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('data', nargs='?', default=os.path.join(REPO, 'data', 'training', 'ports.csv'))
    parser.add_argument('--capacity', type=float, default=10)
    parser.add_argument('--output', default=os.path.join(REPO, 'prediction', 'model.json'))
    args = parser.parse_args()

    moments, inputs, targets = windows(read_loads(args.data, args.capacity))
    if len(targets) < 1000 or targets.sum() < 50:
        raise SystemExit('Pas assez de mesures : %d fenetres' % len(targets))

    # Separation dans le temps : les liens d'un meme chemin portent le meme
    # trafic, un tirage au hasard mettrait des copies des deux cotes.
    begin, length = moments.min(), moments.max() - moments.min()
    split = begin + (1 - TEST_SHARE) * length
    tune = begin + (1 - 2 * TEST_SHARE) * length
    train = moments < split - HORIZON
    test = moments >= split + WINDOW
    first = moments < tune - HORIZON
    middle = train & (moments >= tune + WINDOW)

    # Seuil d'alerte choisi sur une partie de l'entrainement, jamais sur
    # les donnees de test
    draft = LogisticRegression(C=10).fit(inputs[first], targets[first])
    risks = draft.predict_proba(inputs[middle])[:, 1]
    threshold = max((round(0.05 * i, 2) for i in range(4, 17)),
                    key=lambda t: f1(risks >= t, targets[middle]))

    model = LogisticRegression(C=10).fit(inputs[train], targets[train])
    forest = RandomForestClassifier(n_estimators=100, min_samples_leaf=10, n_jobs=4, random_state=0)
    forest.fit(inputs[train], targets[train])

    x, y = inputs[test], targets[test]
    print('Entrainement : %d fenetres | Test : %d fenetres, dont %d avant une surcharge'
          % (train.sum(), test.sum(), y.sum()))
    print('Question : le lien depassera-t-il %d %% dans les %d s ?\n' % (100 * OVERLOAD, HORIZON))
    print('%-24s %12s %15s %8s' % ('Methode', 'Annoncees', 'Alertes justes', 'F1'))
    scores = {
        'always_alert': score('Toujours alerter', np.ones(len(y), bool), y),
        'trend': score('Prolonger la tendance', trend(x) >= OVERLOAD, y),
        'logistic_regression': score('Regression logistique', model.predict_proba(x)[:, 1] >= threshold, y),
        'random_forest': score('Foret aleatoire', forest.predict_proba(x)[:, 1] >= threshold, y),
    }
    with open(args.output, 'w', encoding='utf-8') as file:
        json.dump({
            'model': 'scikit-learn LogisticRegression',
            'window': WINDOW, 'horizon_s': HORIZON, 'overload': OVERLOAD,
            'threshold': threshold,
            'weights': [round(float(w), 6) for w in model.coef_[0]],
            'intercept': round(float(model.intercept_[0]), 6),
            'training_windows': int(train.sum()), 'test_windows': int(test.sum()),
            'test_scores': scores,
        }, file, indent=2)
        file.write('\n')
    print('\nModele enregistre (regression logistique, seuil %.2f) : %s' % (threshold, args.output))


if __name__ == '__main__':
    main()
