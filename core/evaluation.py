"""
Évaluation : routage classique (horaires théoriques) vs routage prédictif (IA + temps réel).

Pour chaque trajet simulé, les deux moteurs proposent un itinéraire ; on mesure
ensuite le temps « réellement » vécu dans une circulation simulée (avec aléas
et incidents). Toutes les données sont SIMULÉES : ces résultats illustrent la
méthode d'évaluation, ils ne remplacent pas une expérimentation terrain.
"""
import random
from collections import defaultdict
from datetime import datetime, timedelta

from . import network as net
from .ai import ground_truth
from .routing import BASE_SPEED, PredictiveWorld, StaticWorld, plan, summarize


class _FakeState:
    rain = 0.0

    def live_factor(self, cover, horizon_min=0):
        return 1.0, False


class ScenarioWorld(PredictiveWorld):
    """Moteur prédictif informé des incidents par le flux d'événements."""

    def __init__(self, depart, rain, incidents):
        super().__init__(_FakeState(), depart, rain=rain, use_live=False)
        self.incidents = incidents

    def factor(self, e, t_min):
        f, b = super().factor(e, t_min)
        for s in e["cover"]:
            if s in self.incidents:
                f *= self.incidents[s]
        return f, b


def _actual(legs, depart, rain, incidents, rng):
    """Temps réellement vécu (vérité terrain simulée)."""
    t = 0.0
    for i, L in enumerate(legs):
        if i > 0 and L["mode"] != "walk" and legs[i - 1]["mode"] != "walk":
            t += net.TRANSFER_PENALTY_MIN
        e0 = L["edges"][0]
        d = depart + timedelta(minutes=t)
        h = d.hour + d.minute / 60
        if L["mode"] == "bus":
            hw = net.BUS_LINES[L["line"]]["headway"]
            lvl = ground_truth(h, d.weekday(), rain, e0["zone"], 1, 0, 1)
            t += rng.uniform(0, hw) + max(0, lvl - 1) * 5
        elif L["mode"] == "petit_taxi":
            lvl = ground_truth(h, d.weekday(), rain, e0["zone"], 0, 0, 1)
            t += rng.uniform(1, 5) + max(0, lvl - 1) * 7 + rain * 5
        elif L["mode"] == "grand_taxi":
            t += rng.uniform(2, 10)
        for e in L["edges"]:
            d = depart + timedelta(minutes=t)
            h = d.hour + d.minute / 60
            if e["mode"] == "walk":
                f = 1 + 0.12 * rain
            else:
                f = ground_truth(h, d.weekday(), rain, e["zone"], int(e["mode"] == "bus"), 0, 1)
                for s in e["cover"]:
                    if s in incidents:
                        f *= incidents[s]
            t += e["km"] / BASE_SPEED[e["mode"]] * 60 * f
    return t


_CACHE = {}


def run(n=220, seed=11):
    if (n, seed) in _CACHE:
        return _CACHE[(n, seed)]
    rng = random.Random(seed)
    random.seed(seed)
    ids = [p for p in net.PLACES if p != "aeroport"]
    hours = [7, 7.5, 8, 8.5, 9, 10, 11, 12, 12.5, 13, 14, 16, 17, 17.5, 18, 18.5, 19, 20, 21]
    weights = [3, 4, 5, 4, 3, 1, 1, 2, 3, 3, 1, 2, 3, 4, 5, 4, 3, 2, 1]
    rows = []
    for _ in range(n):
        o, d = rng.sample(ids, 2)
        h = rng.choices(hours, weights)[0] + rng.uniform(0, 0.25)
        wd = rng.randint(0, 6)
        base = datetime(2026, 11, 16) + timedelta(days=wd)
        depart = base.replace(hour=int(h), minute=int((h % 1) * 60))
        rain = rng.choice([0, 0, 0, 0.4, 0.8])
        incidents = {}
        if rng.random() < 0.35:
            for s in rng.sample(net.ROAD_SEGMENTS, rng.randint(1, 2)):
                incidents[s] = rng.choice([1.6, 2.2, 3.0])
        sw = StaticWorld(_FakeState(), depart, rain=0, use_live=False)
        pw = ScenarioWorld(depart, rain, incidents)
        ls = plan(o, d, sw, "equilibre")
        lp = plan(o, d, pw, "equilibre")
        if not ls or not lp:
            continue
        ss, sp = summarize(ls, sw, o, d), summarize(lp, pw, o, d)
        seed_trip = rng.random()
        a_s = _actual(ls, depart, rain, incidents, random.Random(seed_trip))
        a_p = _actual(lp, depart, rain, incidents, random.Random(seed_trip))
        main = max(sp["legs"], key=lambda L: L["km"])["mode"]
        rows.append({"hour": int(h), "static_ann": ss["duration"], "pred_ann": sp["duration"],
                     "static_act": a_s, "pred_act": a_p, "rain": rain > 0, "incident": bool(incidents),
                     "main_mode": main})
    N = len(rows)

    def mean(xs):
        xs = list(xs)
        return sum(xs) / max(1, len(xs))

    ms, mp = mean(r["static_act"] for r in rows), mean(r["pred_act"] for r in rows)
    err_s = mean(abs(r["static_act"] - r["static_ann"]) for r in rows)
    err_p = mean(abs(r["pred_act"] - r["pred_ann"]) for r in rows)
    punct_s = mean(abs(r["static_act"] - r["static_ann"]) <= 5 for r in rows) * 100
    punct_p = mean(abs(r["pred_act"] - r["pred_ann"]) <= 5 for r in rows) * 100
    by_hour = defaultdict(lambda: [[], []])
    for r in rows:
        by_hour[r["hour"]][0].append(r["static_act"])
        by_hour[r["hour"]][1].append(r["pred_act"])
    hours_sorted = sorted(by_hour)
    cond = {}
    for label, f in [("Sans aléa", lambda r: not r["rain"] and not r["incident"]),
                     ("Pluie", lambda r: r["rain"]), ("Incident", lambda r: r["incident"])]:
        sub = [r for r in rows if f(r)]
        if sub:
            a, b = mean(r["static_act"] for r in sub), mean(r["pred_act"] for r in sub)
            cond[label] = {"n": len(sub), "static": round(a, 1), "pred": round(b, 1),
                           "gain": round((a - b) / a * 100, 1)}
    share = defaultdict(int)
    for r in rows:
        share[r["main_mode"]] += 1
    res = {
        "n": N, "mean_static": round(ms, 1), "mean_pred": round(mp, 1),
        "gain_pct": round((ms - mp) / ms * 100, 1), "gain_min": round(ms - mp, 1),
        "err_static": round(err_s, 1), "err_pred": round(err_p, 1),
        "punct_static": round(punct_s), "punct_pred": round(punct_p),
        "hours": [f"{h}h" for h in hours_sorted],
        "hour_static": [round(mean(by_hour[h][0]), 1) for h in hours_sorted],
        "hour_pred": [round(mean(by_hour[h][1]), 1) for h in hours_sorted],
        "conditions": cond,
        "share": {net.MODES[k]["label"]: round(v / N * 100) for k, v in share.items()},
        "total_hours_saved": round((ms - mp) * N / 60, 1),
    }
    _CACHE[(n, seed)] = res
    return res
