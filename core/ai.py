"""
Module IA : prédiction du niveau de congestion (multiplicateur du temps de parcours).

Le modèle (Gradient Boosting) est entraîné sur un HISTORIQUE SIMULÉ qui reproduit
les tendances d'une ville moyenne marocaine (pointes du matin, de midi et du soir,
vendredi, week-end, pluie, période universitaire, événements). En déploiement réel,
il suffit de remplacer `generate_history()` par les données collectées
(GPS des bus, capteurs, applications de taxis).

Valeur prédite : 1.0 = circulation fluide ; 2.0 = le trajet prend deux fois plus de temps.
"""
import math
import os
import random
import threading

import joblib
import numpy as np
from sklearn.ensemble import GradientBoostingRegressor
from sklearn.metrics import mean_absolute_error, r2_score
from sklearn.model_selection import train_test_split

ZONES = ["centre", "universitaire", "industriel", "residentiel", "peripherie"]
MODEL_VERSION = 3
MODEL_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "model.joblib")

FEATURE_GROUPS = {
    "Heure de la journée": ["hour_sin", "hour_cos", "hour"],
    "Jour de la semaine": ["weekday", "is_friday", "is_weekend"],
    "Météo (pluie)": ["rain"],
    "Zone de la ville": [f"zone_{z}" for z in ZONES],
    "Événement / incident": ["event"],
    "Période universitaire": ["univ_period"],
    "Mode (bus / taxi)": ["mode_bus"],
}
FEATURES = ["hour_sin", "hour_cos", "hour", "weekday", "is_friday", "is_weekend", "rain", "event",
            "univ_period"] + [f"zone_{z}" for z in ZONES] + ["mode_bus"]


def _g(x, mu, sd):
    return math.exp(-((x - mu) ** 2) / (2 * sd * sd))


def ground_truth(hour, weekday, rain, zone, mode_bus, event, univ_period, noise=True):
    """Comportement « réel » simulé de la circulation."""
    base = {"centre": 1.12, "universitaire": 1.04, "industriel": 1.03, "residentiel": 1.0, "peripherie": 0.96}[zone]
    weekend = weekday >= 5
    friday = weekday == 4
    am = {"centre": .55, "universitaire": .60 if univ_period else .20, "industriel": .50,
          "residentiel": .35, "peripherie": .18}[zone]
    noon = {"centre": .35, "universitaire": .30 if univ_period else .10, "industriel": .20,
            "residentiel": .18, "peripherie": .12}[zone]
    pm = {"centre": .62, "universitaire": .28, "industriel": .38, "residentiel": .42, "peripherie": .25}[zone]
    if weekend:
        am *= 0.25
        noon *= 0.7
        pm *= 0.85
    f = base
    f += am * _g(hour, 8.0, 0.85)
    f += noon * _g(hour, 12.8, 0.8)
    f += pm * _g(hour, 18.1, 1.15)
    if friday:
        f += (0.28 if zone == "centre" else 0.10) * _g(hour, 13.2, 0.6)
    if weekend and zone == "peripherie":
        f += 0.30 * _g(hour, 17.0, 1.5)  # centres commerciaux
    if hour < 6 or hour >= 23:
        f = 0.88 + (f - base) * 0.2
    peak = max(_g(hour, 8.0, 1.2), _g(hour, 18.1, 1.5))
    f += rain * (0.18 + 0.22 * peak)
    f += event * 0.45
    if mode_bus:
        f *= 1.06  # arrêts, montées et descentes
    if noise:
        f *= math.exp(random.gauss(0, 0.06))
    return max(0.8, f)


def features(hour, weekday, rain, zone, mode_bus, event, univ_period):
    row = {
        "hour_sin": math.sin(2 * math.pi * hour / 24), "hour_cos": math.cos(2 * math.pi * hour / 24),
        "hour": hour, "weekday": weekday, "is_friday": int(weekday == 4), "is_weekend": int(weekday >= 5),
        "rain": rain, "event": event, "univ_period": univ_period, "mode_bus": mode_bus,
    }
    for z in ZONES:
        row[f"zone_{z}"] = int(z == zone)
    return [row[f] for f in FEATURES]


def generate_history(n=24000, seed=42):
    random.seed(seed)
    X, y, zones = [], [], []
    for _ in range(n):
        hour = random.uniform(0, 24)
        wd = random.randint(0, 6)
        rain = random.choice([0, 0, 0, 0, 0, 0.3, 0.6, 1.0])
        zone = random.choice(ZONES)
        mb = random.randint(0, 1)
        ev = 1 if random.random() < 0.05 else 0
        up = 1 if random.random() < 0.75 else 0
        X.append(features(hour, wd, rain, zone, mb, ev, up))
        y.append(ground_truth(hour, wd, rain, zone, mb, ev, up))
        zones.append(zone)
    return np.array(X), np.array(y), zones


class CongestionModel:
    def __init__(self):
        self.model = None
        self.metrics = {}
        self.importance = {}
        self.resid_sd = {}
        self._lock = threading.Lock()
        self._cache = {}

    # ------------------------------------------------------------------
    def load_or_train(self):
        if os.path.exists(MODEL_PATH):
            try:
                blob = joblib.load(MODEL_PATH)
                if blob.get("version") == MODEL_VERSION:
                    self.model, self.metrics = blob["model"], blob["metrics"]
                    self.importance, self.resid_sd = blob["importance"], blob["resid_sd"]
                    return self
            except Exception:
                pass
        self.train()
        return self

    def train(self):
        X, y, zones = generate_history()
        idx = np.arange(len(y))
        tr, te = train_test_split(idx, test_size=0.2, random_state=7)
        m = GradientBoostingRegressor(n_estimators=260, max_depth=4, learning_rate=0.08, subsample=0.9,
                                      random_state=7)
        m.fit(X[tr], y[tr])
        pred = m.predict(X[te])
        # Référence naïve : moyenne horaire globale (ce que donnerait un horaire statique)
        naive = np.full_like(y[te], y[tr].mean())
        self.metrics = {
            "mae": float(mean_absolute_error(y[te], pred)),
            "r2": float(r2_score(y[te], pred)),
            "mae_naive": float(mean_absolute_error(y[te], naive)),
            "n_train": int(len(tr)), "n_test": int(len(te)),
            "mape": float(np.mean(np.abs(pred - y[te]) / y[te]) * 100),
        }
        imp = dict(zip(FEATURES, m.feature_importances_))
        self.importance = {g: float(sum(imp[f] for f in fs)) for g, fs in FEATURE_GROUPS.items()}
        res = y[te] - pred
        zt = [zones[i] for i in te]
        self.resid_sd = {z: float(np.std([r for r, zz in zip(res, zt) if zz == z])) for z in ZONES}
        self.model = m
        os.makedirs(os.path.dirname(MODEL_PATH), exist_ok=True)
        joblib.dump({"version": MODEL_VERSION, "model": m, "metrics": self.metrics,
                     "importance": self.importance, "resid_sd": self.resid_sd}, MODEL_PATH)
        self._cache.clear()
        return self

    # ------------------------------------------------------------------
    def predict(self, hour, weekday, rain, zone, mode_bus=0, event=0, univ_period=1):
        key = (round(hour * 4) / 4, weekday, round(rain, 1), zone, mode_bus, event, univ_period)
        v = self._cache.get(key)
        if v is None:
            with self._lock:
                v = float(self.model.predict([features(key[0], weekday, key[2], zone, mode_bus, event, univ_period)])[0])
            if len(self._cache) > 20000:
                self._cache.clear()
            self._cache[key] = v
        return v

    def forecast_day(self, zone, weekday, rain, univ_period=1, mode_bus=0):
        hours = [h / 2 for h in range(0, 48)]
        return hours, [self.predict(h, weekday, rain, zone, mode_bus, 0, univ_period) for h in hours]


MODEL = CongestionModel()
