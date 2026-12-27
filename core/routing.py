"""
Moteur de routage prédictif multimodal.

Algorithme : Dijkstra « dépendant du temps » sur un graphe multimodal
(marche, bus, petit taxi, grand taxi). Le temps de chaque tronçon est estimé
pour l'HEURE À LAQUELLE l'usager y passera, grâce au modèle IA, puis corrigé
par l'état temps réel (capteurs, incidents) reçu via le bus d'événements.
"""
import heapq
import itertools
import math
from collections import defaultdict
from datetime import datetime, timedelta

from . import network as net
from .ai import MODEL

PROFILES = {
    "rapide":      {"label": "Le plus rapide", "w_cost": 0.0, "w_transfer": 1.0, "w_walk": 0.0},
    "equilibre":   {"label": "Équilibré temps / prix", "w_cost": 1.2, "w_transfer": 3.0, "w_walk": 0.5},
    "economique":  {"label": "Le moins cher", "w_cost": 6.0, "w_transfer": 2.0, "w_walk": 0.0},
    "confort":     {"label": "Moins de correspondances", "w_cost": 0.6, "w_transfer": 12.0, "w_walk": 3.0},
}

OUT = defaultdict(list)
for _e in net.EDGES:
    OUT[_e["src"]].append(_e)

BASE_SPEED = {m: v["speed"] for m, v in net.MODES.items()}


# ----------------------------------------------------------------------------
# Fonctions de « monde » : comment estimer un tronçon et une attente
# ----------------------------------------------------------------------------
class PredictiveWorld:
    """Estimation IA + temps réel (utilisée par la plateforme)."""

    def __init__(self, state, depart, rain=None, use_live=True):
        self.state = state
        self.depart = depart
        self.rain = state.rain if rain is None else rain
        self.use_live = use_live

    def _hour(self, t_min):
        d = self.depart + timedelta(minutes=t_min)
        return d.hour + d.minute / 60, d.weekday()

    def factor(self, e, t_min):
        """Multiplicateur de temps sur l'arête e si on y entre à t_min."""
        if e["mode"] == "walk":
            return 1.0 + 0.12 * self.rain, False
        h, wd = self._hour(t_min)
        f = MODEL.predict(h, wd, self.rain, e["zone"], int(e["mode"] == "bus"), 0, 1)
        blocked = False
        if self.use_live:
            horizon = (self.depart - datetime.now()).total_seconds() / 60 + t_min
            if horizon < 90:
                lf, blocked = self.state.live_factor(e["cover"], max(0, horizon))
                f *= lf
        return f, blocked

    def wait(self, e, t_min):
        h, wd = self._hour(t_min)
        if e["mode"] == "bus":
            hw = net.BUS_LINES[e["line"]]["headway"]
            lvl = MODEL.predict(h, wd, self.rain, e["zone"], 1, 0, 1)
            return hw / 2 + max(0, lvl - 1) * 4  # retards → attente plus longue
        if e["mode"] == "petit_taxi":
            lvl = MODEL.predict(h, wd, self.rain, e["zone"], 0, 0, 1)
            return 3 + max(0, lvl - 1) * 6 + self.rain * 4  # taxis plus rares en pointe / pluie
        if e["mode"] == "grand_taxi":
            return 6.0
        return 0.0

    def zone_sd(self, e):
        return MODEL.resid_sd.get(e["zone"], 0.1)


class StaticWorld(PredictiveWorld):
    """Planificateur classique : horaires théoriques, circulation supposée fluide."""

    def factor(self, e, t_min):
        return 1.0, False

    def wait(self, e, t_min):
        if e["mode"] == "bus":
            return net.BUS_LINES[e["line"]]["headway"] / 2
        if e["mode"] == "petit_taxi":
            return 3.0
        if e["mode"] == "grand_taxi":
            return 6.0
        return 0.0


# ----------------------------------------------------------------------------
def _fare(e, prev_mode, prev_line):
    if e["mode"] == "bus":
        return 0.0 if (prev_mode == "bus" and prev_line == e.get("line")) else net.FARES["bus"]
    if e["mode"] == "petit_taxi":
        return net.FARES["petit_taxi_base"] + net.FARES["petit_taxi_km"] * e["km"]
    if e["mode"] == "grand_taxi":
        return net.FARES["grand_taxi"]
    return 0.0


def plan(origin, dest, world, profile="rapide", modes=None, max_walk_km=1.6):
    modes = set(modes or net.MODES)
    modes.add("walk")
    P = PROFILES[profile]
    cnt = itertools.count()
    # état : (noeud, mode courant, ligne)
    start = (origin, None, None)
    best = {start: 0.0}
    heap = [(0.0, next(cnt), start, 0.0, 0.0, 0, 0.0, None)]
    labels = {}
    while heap:
        score, _, st, t, cost, transfers, walk, parent = heapq.heappop(heap)
        if st in labels:
            continue
        labels[st] = (t, cost, transfers, walk, parent, score)
        node, mode, line = st
        if node == dest:
            return _build(st, labels, world)
        for e in OUT[node]:
            m = e["mode"]
            if m not in modes:
                continue
            if m in ("petit_taxi", "grand_taxi") and mode == m:
                continue  # pas d'enchaînement taxi → taxi
            if m == "walk" and walk + e["km"] > max_walk_km:
                continue
            boarding = m != "walk" and not (m == mode and (m != "bus" or line == e.get("line")))
            w = world.wait(e, t) if boarding else 0.0
            f, blocked = world.factor(e, t + w)
            if blocked:
                continue
            ride = e["km"] / BASE_SPEED[m] * 60 * f
            nt = t + w + ride
            ntr = transfers + (1 if boarding and mode not in (None, "walk") else 0)
            if boarding and mode not in (None, "walk"):
                nt += net.TRANSFER_PENALTY_MIN
            ncost = cost + (_fare(e, mode, line) if boarding else 0.0)
            nwalk = walk + (e["km"] if m == "walk" else 0)
            nscore = nt + P["w_cost"] * ncost + P["w_transfer"] * ntr + P["w_walk"] * nwalk * 10
            nst = (e["dst"], m, e.get("line"))
            if nscore < best.get(nst, math.inf):
                best[nst] = nscore
                heapq.heappush(heap, (nscore, next(cnt), nst, nt, ncost, ntr, nwalk,
                                      (st, e, w, ride, f)))
    return None


def _build(final, labels, world):
    steps = []
    st = final
    while labels[st][4] is not None:
        prev, e, w, ride, f = labels[st][4]
        steps.append({"edge": e, "wait": w, "ride": ride, "factor": f})
        st = prev
    steps.reverse()
    legs = []
    t = 0.0
    for s in steps:
        e = s["edge"]
        same = legs and legs[-1]["mode"] == e["mode"] and legs[-1].get("line") == e.get("line") and s["wait"] == 0
        if same:
            L = legs[-1]
            L["to"] = e["dst"]
            L["stops"].append(e["dst"])
            L["km"] += e["km"]
            L["ride"] += s["ride"]
            L["free"] += e["km"] / BASE_SPEED[e["mode"]] * 60
            L["edges"].append(e)
        else:
            legs.append({"mode": e["mode"], "line": e.get("line"), "from": e["src"], "to": e["dst"],
                         "stops": [e["src"], e["dst"]], "km": e["km"], "wait": s["wait"], "ride": s["ride"],
                         "free": e["km"] / BASE_SPEED[e["mode"]] * 60, "edges": [e], "start": t})
        t += s["wait"] + s["ride"]
    return legs


def summarize(legs, world, origin, dest):
    """Transforme les étapes en itinéraire lisible + indicateurs."""
    if legs is None:
        return None
    depart = world.depart
    t = 0.0
    out_legs, cost, co2, walk, var = [], 0.0, 0.0, 0.0, 0.0
    prev_mode, prev_line = None, None
    covered = set()
    transfers = -1
    static_total = 0.0
    for i, L in enumerate(legs):
        if i > 0 and L["mode"] != "walk" and legs[i - 1]["mode"] != "walk":
            t += net.TRANSFER_PENALTY_MIN
        t_wait_start = t
        t += L["wait"]
        t_dep = t
        t += L["ride"]
        m = L["mode"]
        if m != "walk":
            transfers += 1
        fare = 0.0
        if m == "bus":
            fare = net.FARES["bus"]
        elif m == "petit_taxi":
            fare = net.FARES["petit_taxi_base"] + net.FARES["petit_taxi_km"] * L["km"]
        elif m == "grand_taxi":
            fare = net.FARES["grand_taxi"]
        cost += fare
        co2 += net.CO2_G_PER_KM[m] * L["km"]
        if m == "walk":
            walk += L["km"]
        for e in L["edges"]:
            covered.update(e["cover"])
            var += (world.zone_sd(e) * e["km"] / BASE_SPEED[m] * 60) ** 2
        var += (L["wait"] * 0.35) ** 2
        static_total += L["free"] + (StaticWorld.wait(None, L["edges"][0], 0) if L["wait"] else 0)
        line = net.BUS_LINES.get(L["line"]) if L["line"] else None
        out_legs.append({
            "mode": m, "mode_label": net.MODES[m]["label"], "icon": net.MODES[m]["icon"],
            "color": line["color"] if line else net.MODES[m]["color"],
            "line": L["line"], "line_name": line["name"] if line else None,
            "from": L["from"], "to": L["to"], "from_name": net.name(L["from"]), "to_name": net.name(L["to"]),
            "n_stops": len(L["stops"]) - 1, "stops_names": [net.name(s) for s in L["stops"]],
            "km": round(L["km"], 2), "wait": round(L["wait"]), "ride": round(L["ride"]),
            "depart": (depart + timedelta(minutes=t_dep)).strftime("%H:%M"),
            "arrive": (depart + timedelta(minutes=t)).strftime("%H:%M"),
            "fare": round(fare, 1),
            "congestion": round(L["ride"] / L["free"], 2) if L["free"] else 1.0,
            "coords": [net.coord(s) for s in L["stops"]],
        })
    total = t
    ci = 1.64 * math.sqrt(var)
    modes_used = []
    for L in out_legs:
        if L["mode"] not in modes_used:
            modes_used.append(L["mode"])
    return {
        "origin": origin, "dest": dest, "origin_name": net.name(origin), "dest_name": net.name(dest),
        "depart": depart.strftime("%H:%M"), "arrive": (depart + timedelta(minutes=total)).strftime("%H:%M"),
        "duration": round(total), "ci": max(1, round(ci)), "cost": round(cost, 1), "co2": round(co2),
        "walk_km": round(walk, 2), "transfers": max(0, transfers), "legs": out_legs,
        "modes": modes_used, "reliability": int(max(55, min(98, 100 - ci / max(total, 1) * 100))),
        "static_estimate": round(static_total), "segments": sorted(covered),
    }


ALTERNATIVES = [
    ("ia", "Recommandé par l'IA", None),
    ("public", "Transport public", {"bus", "walk"}),
    ("taxi", "Taxi", {"petit_taxi", "grand_taxi", "walk"}),
]


def plan_alternatives(origin, dest, state, depart=None, profile="rapide", modes=None, max_walk_km=1.6):
    depart = depart or datetime.now()
    world = PredictiveWorld(state, depart)
    results, seen = [], set()
    for key, label, mset in ALTERNATIVES:
        allowed = set(modes or net.MODES)
        if mset:
            allowed &= mset
            if allowed <= {"walk"} and key != "ia":
                continue
        prof = profile if key == "ia" else ("economique" if key == "public" else "rapide")
        legs = plan(origin, dest, world, prof, allowed, max_walk_km)
        r = summarize(legs, world, origin, dest)
        if not r:
            continue
        sig = tuple((L["mode"], L["line"], L["from"], L["to"]) for L in r["legs"])
        if sig in seen:
            continue
        seen.add(sig)
        r["key"], r["label"] = key, label
        results.append(r)
    if results:
        results[0]["recommended"] = True
    return results


def explain(route, state):
    """Pourquoi cet itinéraire ? Raisons lisibles à partir des prédictions."""
    reasons = []
    for L in route["legs"]:
        if L["mode"] == "walk":
            continue
        c = L["congestion"]
        if c >= 1.5:
            reasons.append(("warn", f"Trafic dense prévu entre {L['from_name'].split(' (')[0]} et "
                                    f"{L['to_name'].split(' (')[0]} vers {L['depart']} (×{c:.1f}) : temps déjà inclus."))
        elif c >= 1.25:
            reasons.append(("info", f"Circulation chargée sur le tronçon {L['from_name'].split(' (')[0]} → "
                                    f"{L['to_name'].split(' (')[0]} (×{c:.1f})."))
    if state.rain > 0.05:
        reasons.append(("info", "Pluie en cours : temps de marche et attente des taxis majorés."))
    segs = set(route["segments"])
    for inc in state.incidents.values():
        near = net._pt_seg_dist((inc["lat"], inc["lon"]), net.coord(route["origin"]), net.coord(route["dest"])) < 1.5
        if inc["segment"] not in segs and near:
            reasons.append(("ok", f"{inc['icon']} {inc['label']} signalé sur {inc['where']} : tronçon évité."))
    diff = route["duration"] - route["static_estimate"]
    if diff >= 3:
        reasons.append(("info", f"Un calculateur classique annoncerait {route['static_estimate']} min : "
                                f"l'IA prévoit {diff} min de plus à cause du trafic attendu."))
    if not reasons:
        reasons.append(("ok", "Circulation fluide prévue sur tout le trajet."))
    return reasons[:6]


def best_departure(origin, dest, state, depart, profile, modes, max_walk_km, steps=(0, 15, 30, 45, 60, 90)):
    out = []
    for m in steps:
        d = depart + timedelta(minutes=m)
        w = PredictiveWorld(state, d)
        r = summarize(plan(origin, dest, w, profile, modes, max_walk_km), w, origin, dest)
        if r:
            out.append({"offset": m, "depart": r["depart"], "arrive": r["arrive"], "duration": r["duration"]})
    if out:
        best = min(out, key=lambda x: x["duration"])
        best["best"] = True
    return out
