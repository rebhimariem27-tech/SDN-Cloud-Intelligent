#!/usr/bin/env python3

"""
Prediction Module

Estimates the probability that a link becomes overloaded in the next
seconds, from its last measurements. The model is a logistic regression
trained offline with scikit-learn (see prediction/train.py) and saved as
JSON: the controller only computes a weighted sum, so it needs no extra
package.

Settings (environment variables of the controller):

    SDN_PREDICT   0 to disable the prediction.
    SDN_MODEL     path of another model file.
"""

import json
import math
import os

from collections import deque


DEFAULT_MODEL = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)
    ))),
    "prediction", "model.json"
)


class LoadPredictor:

    # Reliability: each warning is compared with what happened next. Below
    # DISTRUST, over at least MIN_CHECKS warnings, the controller goes back
    # to the reactive mode. The forecasts are still checked in the
    # background, and used again above TRUST.
    LAST_CHECKS = 20
    MIN_CHECKS = 10
    DISTRUST = 0.3
    TRUST = 0.5

    def __init__(self, logger, overload=0.8):

        self.enabled = False
        self.overload = overload

        self.trusted = True
        self.checks = deque(maxlen=self.LAST_CHECKS)

        # Link -> seconds left for its announced overload to happen
        self.announced = {}

        # Link -> last loads, the most recent at the end
        self.history = {}

        if os.environ.get("SDN_PREDICT", "1") == "0":
            return

        path = os.environ.get("SDN_MODEL", DEFAULT_MODEL)

        try:
            with open(path, encoding="utf-8") as file:
                model = json.load(file)
            self.weights = [float(value) for value in model["weights"]]
            self.intercept = float(model["intercept"])
            self.horizon = int(model["horizon_s"])
            self.threshold = float(model["threshold"])
            self.window = len(self.weights)
            self.enabled = bool(self.weights)
        except FileNotFoundError:
            logger.info("[PREDICTION] Off: no model at %s", path)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.error("[PREDICTION] Off: invalid model: %s", exc)

        if self.enabled:
            logger.info(
                "[PREDICTION] On: overloads forecast %d s ahead",
                self.horizon
            )

    def observe(self, link, load):
        """Add a measurement."""
        if not self.enabled:
            return

        self.history.setdefault(
            link, deque(maxlen=len(self.weights))
        ).append(load)

        if link in self.announced:
            self.announced[link] -= 1
            if load >= self.overload or not self.announced[link]:
                del self.announced[link]
                self.checks.append(load >= self.overload)
                self.review()

        elif load < self.overload and self.risk(link) >= self.threshold:
            self.announced[link] = self.horizon

    def reliability(self):
        """Share of the last warnings that were right."""
        return sum(self.checks) / len(self.checks) if self.checks else 1.0

    def review(self):

        if len(self.checks) < self.MIN_CHECKS:
            return

        if self.trusted and self.reliability() < self.DISTRUST:
            self.trusted = False
            self.checks.clear()
        elif not self.trusted and self.reliability() >= self.TRUST:
            self.trusted = True
            self.checks.clear()

    def risk(self, link):
        """Probability of an overload soon, 0 if unknown yet."""

        loads = self.history.get(link, ())

        if not self.enabled or len(loads) < len(self.weights):
            return 0.0

        value = self.intercept + sum(
            weight * load for weight, load in zip(self.weights, loads)
        )
        return 1 / (1 + math.exp(-max(-50.0, min(50.0, value))))

    def warns(self, link):
        return (
            self.enabled and self.trusted
            and self.risk(link) >= self.threshold
        )

    def forget(self, links):
        """Restart links whose traffic was changed by the controller.

        Moving a flow makes a sudden step, which is not a trend. It may also
        have prevented the announced overload: nobody can tell whether the
        warning was right, so it is not counted.
        """
        for link in links:
            self.history.pop(link, None)
            self.announced.pop(link, None)
