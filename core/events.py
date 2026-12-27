"""
Architecture orientée événements (Event-Driven Architecture).

Dans le prototype, le bus d'événements est en mémoire (pub/sub) avec la même
sémantique qu'un broker (Apache Kafka, RabbitMQ...) : des PRODUCTEURS publient
sur des TOPICS, des CONSOMMATEURS indépendants s'y abonnent et réagissent.
Remplacer `EventBus` par un client Kafka ne change pas le reste du code.
"""
import itertools
import json
import math
import queue
import random
import threading
import time
from collections import defaultdict, deque
from datetime import datetime

from . import network as net
from .ai import MODEL

# ----------------------------------------------------------------------------
# Catalogue des topics
# ----------------------------------------------------------------------------
TOPICS = {
    "gps.bus.position":     ("Flotte de bus (GPS)", "Position et retard de chaque bus"),
    "traffic.sensor.speed": ("Capteurs de trafic", "Vitesse mesurée sur un tronçon"),
    "weather.update":       ("Service météo", "Intensité de la pluie"),
    "incident.reported":    ("Opérateur / usagers", "Accident, travaux, route fermée"),
    "incident.cleared":     ("Opérateur", "Fin d'un incident"),
    "trip.requested":       ("Application usager", "Demande d'itinéraire"),
    "route.computed":       ("Moteur de routage", "Itinéraire calculé"),
    "route.alert":          ("Service d'alertes", "Itinéraire d'un usager impacté"),
    "prediction.updated":   ("Moteur IA", "Prévisions de congestion recalculées"),
}

CONSUMERS = {
    "state-store":        ("Stockage d'état temps réel", ["gps.*", "traffic.*", "weather.*", "incident.*"]),
    "prediction-engine":  ("Moteur de prédiction IA", ["weather.update", "incident.*"]),
    "routing-engine":     ("Moteur de routage prédictif", ["trip.requested"]),
    "alert-service":      ("Service d'alertes usagers", ["incident.reported", "traffic.sensor.speed"]),
    "analytics":          ("Analytique & tableau de bord", ["*"]),
}

INCIDENT_TYPES = {
    "accident": {"label": "Accident", "factor": 2.2, "blocked": False, "icon": "💥", "minutes": 25},
    "travaux":  {"label": "Travaux", "factor": 1.6, "blocked": False, "icon": "🚧", "minutes": 120},
    "fermeture": {"label": "Route fermée", "factor": 1.0, "blocked": True, "icon": "⛔", "minutes": 45},
    "evenement": {"label": "Événement (match, marché…)", "factor": 1.8, "blocked": False, "icon": "🎟️", "minutes": 90},
    "panne_bus": {"label": "Bus en panne", "factor": 1.35, "blocked": False, "icon": "🔧", "minutes": 20},
}


def _match(pattern, topic):
    if pattern == "*":
        return True
    if pattern.endswith(".*"):
        return topic.startswith(pattern[:-1])
    return pattern == topic


class EventBus:
    def __init__(self):
        self._subs = []  # (consumer, pattern, handler)
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self.log = deque(maxlen=400)
        self.counts = defaultdict(int)
        self.recent = defaultdict(lambda: deque(maxlen=5000))
        self.consumer_stats = defaultdict(lambda: {"processed": 0, "total_ms": 0.0})
        self._listeners = []  # files SSE
        self.started = time.time()

    def subscribe(self, consumer, pattern, handler):
        with self._lock:
            self._subs.append((consumer, pattern, handler))

    def listen(self):
        q = queue.Queue(maxsize=300)
        with self._lock:
            self._listeners.append(q)
        return q

    def unlisten(self, q):
        with self._lock:
            if q in self._listeners:
                self._listeners.remove(q)

    def broadcast(self, kind, data):
        """Envoi direct aux navigateurs connectés (Server-Sent Events)."""
        msg = json.dumps({"kind": kind, "data": data}, ensure_ascii=False, default=str)
        with self._lock:
            listeners = list(self._listeners)
        for q in listeners:
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass

    def publish(self, topic, payload, source=None):
        ev = {"id": next(self._ids), "topic": topic, "ts": time.time(),
              "time": datetime.now().strftime("%H:%M:%S"), "source": source or TOPICS.get(topic, ("?",))[0],
              "payload": payload}
        now = time.time()
        with self._lock:
            self.counts[topic] += 1
            self.recent[topic].append(now)
            subs = [s for s in self._subs if _match(s[1], topic)]
            quiet = topic == "gps.bus.position"
            if not quiet or ev["id"] % 25 == 0:
                self.log.append(ev)
        delivered = []
        for consumer, _p, handler in subs:
            t0 = time.perf_counter()
            try:
                handler(ev)
            except Exception as exc:  # un consommateur en erreur ne bloque pas les autres
                print(f"[EDA] {consumer} a échoué sur {topic}: {exc}")
            st = self.consumer_stats[consumer]
            st["processed"] += 1
            st["total_ms"] += (time.perf_counter() - t0) * 1000
            delivered.append(consumer)
        ev["consumers"] = delivered
        if topic != "gps.bus.position":
            self.broadcast("event", {k: ev[k] for k in ("id", "topic", "time", "source", "payload", "consumers")})
        return ev

    def rate_per_min(self, topic):
        now = time.time()
        dq = self.recent[topic]
        return sum(1 for t in dq if now - t <= 60)

    def stats(self):
        topics = []
        for t, (prod, desc) in TOPICS.items():
            topics.append({"topic": t, "producer": prod, "desc": desc, "total": self.counts[t],
                           "per_min": self.rate_per_min(t)})
        consumers = []
        for c, (label, patterns) in CONSUMERS.items():
            st = self.consumer_stats[c]
            n = st["processed"]
            consumers.append({"id": c, "label": label, "topics": patterns, "processed": n,
                              "avg_ms": round(st["total_ms"] / n, 3) if n else 0})
        total = sum(self.counts.values())
        per_min = sum(x["per_min"] for x in topics)
        return {"topics": topics, "consumers": consumers, "total": total, "per_min": per_min,
                "uptime_min": round((time.time() - self.started) / 60, 1)}


SEG_MID = net.SEG_MID


# ----------------------------------------------------------------------------
# État de la ville (alimenté uniquement par les événements)
# ----------------------------------------------------------------------------
class CityState:
    def __init__(self):
        self.lock = threading.RLock()
        self.rain = 0.0
        self.live = {s: 1.0 for s in net.ROAD_SEGMENTS}  # écart mesuré / prédit
        self.incidents = {}
        self.buses = {}
        self.watches = {}  # itinéraires suivis : trip_id -> dict
        self.alerts = deque(maxlen=50)
        self.prediction_version = 1
        self.last_prediction = datetime.now()

    # -------- lecture pour le moteur de routage
    def incident_effect(self, seg):
        f, blocked = 1.0, False
        for inc in self.incidents.values():
            if inc["segment"] == seg:
                f *= inc["factor"]
                blocked = blocked or inc["blocked"]
        return f, blocked

    def live_factor(self, cover, horizon_min=0):
        if not cover:
            return 1.0, False
        with self.lock:
            fs, blocked = [], False
            for s in cover:
                f = self.live.get(s, 1.0)
                fi, bl = self.incident_effect(s)
                blocked = blocked or bl
                # l'écart mesuré s'estompe avec l'horizon de prévision ; l'incident dure
                decay = max(0.0, 1 - horizon_min / 45)
                fs.append((f ** decay) * fi)
            return max(fs), blocked

    def segment_level(self, seg, now=None):
        now = now or datetime.now()
        a, b = seg.split("|")
        z = net.edge_zone(a, b)
        h = now.hour + now.minute / 60
        pred = MODEL.predict(h, now.weekday(), self.rain, z, 0, 0, 1)
        live, blocked = self.live_factor([seg])
        return pred * live, blocked

    def snapshot(self):
        now = datetime.now()
        with self.lock:
            segs = []
            for s in net.ROAD_SEGMENTS:
                lvl, blocked = self.segment_level(s, now)
                a, b = s.split("|")
                segs.append({"id": s, "a": net.coord(a), "b": net.coord(b), "level": round(lvl, 2),
                             "blocked": blocked})
            buses = [dict(b) for b in self.buses.values()]
            inc = [dict(i) for i in self.incidents.values()]
        avg = sum(x["level"] for x in segs) / len(segs)
        return {"time": now.strftime("%H:%M:%S"), "rain": self.rain, "segments": segs, "buses": buses,
                "incidents": inc, "avg_level": round(avg, 2),
                "delay_avg": round(sum(b["delay"] for b in buses) / max(1, len(buses)), 1)}


STATE = CityState()
BUS = EventBus()


# ----------------------------------------------------------------------------
# Consommateurs
# ----------------------------------------------------------------------------
def _state_store(ev):
    p, t = ev["payload"], ev["topic"]
    with STATE.lock:
        if t == "gps.bus.position":
            STATE.buses[p["bus"]] = p
        elif t == "traffic.sensor.speed":
            s = p["segment"]
            STATE.live[s] = 0.6 * STATE.live.get(s, 1.0) + 0.4 * p["observed_vs_predicted"]
        elif t == "weather.update":
            STATE.rain = p["rain"]
        elif t == "incident.reported":
            STATE.incidents[p["id"]] = p
        elif t == "incident.cleared":
            STATE.incidents.pop(p["id"], None)


_last_pred = [0.0]


def _prediction_engine(ev):
    # Recalcule les prévisions quand le contexte change (limité à 1 fois / 5 s)
    if time.time() - _last_pred[0] < 5:
        return
    _last_pred[0] = time.time()
    STATE.prediction_version += 1
    STATE.last_prediction = datetime.now()
    BUS.publish("prediction.updated", {"version": STATE.prediction_version, "cause": ev["topic"]},
                source="Moteur IA")


def _alert_service(ev):
    p, t = ev["payload"], ev["topic"]
    if t == "incident.reported":
        segs = {p["segment"]}
        reason = f"{p['label']} sur {p['where']}"
    elif t == "traffic.sensor.speed" and p["observed_vs_predicted"] > 1.45:
        segs = {p["segment"]}
        reason = f"Ralentissement anormal sur {p['where']}"
    else:
        return
    now = time.time()
    with STATE.lock:
        for tid, w in list(STATE.watches.items()):
            if now - w["created"] > 7200:
                STATE.watches.pop(tid, None)
                continue
            if w["segments"] & segs and tid not in w.get("alerted", set()):
                w.setdefault("alerted", set()).add(tid)
                alert = {"trip_id": tid, "user": w["user"], "message": reason,
                         "origin": w["origin"], "dest": w["dest"], "time": datetime.now().strftime("%H:%M")}
                STATE.alerts.appendleft(alert)
                BUS.publish("route.alert", alert, source="Service d'alertes")


def _routing_engine(ev):
    # Le calcul est fait de façon synchrone par la requête web (voir app.py) ;
    # ce consommateur trace la demande pour l'analytique.
    pass


def _analytics(ev):
    pass


BUS.subscribe("state-store", "gps.*", _state_store)
BUS.subscribe("state-store", "traffic.*", _state_store)
BUS.subscribe("state-store", "weather.*", _state_store)
BUS.subscribe("state-store", "incident.*", _state_store)
BUS.subscribe("prediction-engine", "weather.update", _prediction_engine)
BUS.subscribe("prediction-engine", "incident.*", _prediction_engine)
BUS.subscribe("alert-service", "incident.reported", _alert_service)
BUS.subscribe("alert-service", "traffic.sensor.speed", _alert_service)
BUS.subscribe("routing-engine", "trip.requested", _routing_engine)
BUS.subscribe("analytics", "*", _analytics)


# ----------------------------------------------------------------------------
# API des incidents (utilisée par l'opérateur et le simulateur)
# ----------------------------------------------------------------------------
_inc_ids = itertools.count(1)


def seg_label(seg):
    a, b = seg.split("|")
    return f"{net.name(a).split(' (')[0]} ↔ {net.name(b).split(' (')[0]}"


def report_incident(kind, segment, minutes=None, source="Opérateur"):
    spec = INCIDENT_TYPES[kind]
    iid = f"INC-{next(_inc_ids):03d}"
    mid = SEG_MID[segment]
    minutes = minutes or spec["minutes"]
    payload = {"id": iid, "type": kind, "label": spec["label"], "icon": spec["icon"], "segment": segment,
               "where": seg_label(segment), "factor": spec["factor"], "blocked": spec["blocked"],
               "lat": mid[0], "lon": mid[1], "created": datetime.now().strftime("%H:%M"),
               "expires_ts": time.time() + minutes * 60, "minutes": minutes}
    BUS.publish("incident.reported", payload, source=source)
    return payload


def clear_incident(iid, source="Opérateur"):
    inc = STATE.incidents.get(iid)
    if inc:
        BUS.publish("incident.cleared", {"id": iid, "where": inc["where"], "label": inc["label"]}, source=source)


def set_weather(rain, source="Service météo"):
    BUS.publish("weather.update", {"rain": round(rain, 2), "label": rain_label(rain)}, source=source)


def rain_label(r):
    if r <= 0.05:
        return "Temps sec"
    if r < 0.4:
        return "Pluie légère"
    if r < 0.75:
        return "Pluie modérée"
    return "Forte pluie"


# ----------------------------------------------------------------------------
# Simulateur : producteurs d'événements (flotte GPS, capteurs, météo, incidents)
# ----------------------------------------------------------------------------
SIM_SPEEDUP = 20  # animation des bus accélérée pour la démonstration


class Simulator(threading.Thread):
    daemon = True

    def __init__(self):
        super().__init__(name="wasla-simulator")
        self.running = True
        self.tick = 0
        self._init_buses()

    def _init_buses(self):
        self.fleet = []
        n = 0
        for lid, line in net.BUS_LINES.items():
            k = 3 if len(line["stops"]) >= 6 else 2
            for i in range(k):
                n += 1
                pos = (len(line["stops"]) - 1) * i / k
                self.fleet.append({"bus": f"B{n:02d}", "line": lid, "pos": pos, "dir": 1 if i % 2 == 0 else -1,
                                   "dwell": 0, "occupancy": random.randint(15, 70)})

    def _bus_tick(self, b):
        stops = net.BUS_LINES[b["line"]]["stops"]
        if b["dwell"] > 0:
            b["dwell"] -= 1
        else:
            i = int(math.floor(b["pos"])) if b["dir"] > 0 else int(math.ceil(b["pos"]))
            j = min(len(stops) - 1, max(0, i + b["dir"]))
            if i == j:
                b["dir"] *= -1
                return self._bus_tick(b)
            seg = net.edge_key(stops[i], stops[j])
            lvl, blocked = STATE.segment_level(seg)
            km = net.haversine_km(net.coord(stops[i]), net.coord(stops[j])) * 1.3
            speed = net.MODES["bus"]["speed"] / lvl * (0.25 if blocked else 1)
            step = (speed * SIM_SPEEDUP / 3600) / max(km, 0.05)
            newpos = b["pos"] + b["dir"] * step
            if (b["dir"] > 0 and newpos >= j) or (b["dir"] < 0 and newpos <= j):
                newpos = j
                b["dwell"] = 2
                b["occupancy"] = max(5, min(95, b["occupancy"] + random.randint(-12, 14)))
                if j in (0, len(stops) - 1):
                    b["dir"] *= -1
            b["pos"] = newpos
        i = int(math.floor(b["pos"]))
        j = min(len(stops) - 1, i + 1)
        t = b["pos"] - i
        ca, cb = net.coord(stops[i]), net.coord(stops[j])
        lat, lon = ca[0] + (cb[0] - ca[0]) * t, ca[1] + (cb[1] - ca[1]) * t
        lvl, _ = STATE.segment_level(net.edge_key(stops[i], stops[j])) if i != j else (1.0, False)
        nxt = stops[j] if b["dir"] > 0 else stops[i]
        BUS.publish("gps.bus.position", {
            "bus": b["bus"], "line": b["line"], "lat": round(lat, 6), "lon": round(lon, 6),
            "next_stop": net.name(nxt), "delay": round(max(0, (lvl - 1.0) * 7), 1), "occupancy": b["occupancy"],
            "color": net.BUS_LINES[b["line"]]["color"]}, source="Flotte de bus (GPS)")

    def _sensors(self):
        for seg in random.sample(net.ROAD_SEGMENTS, 3):
            cur = STATE.live.get(seg, 1.0)
            obs = cur * math.exp(random.gauss(0, 0.07))
            obs = 1 + (obs - 1) * 0.85  # retour vers la prévision
            if random.random() < 0.02:
                obs *= random.uniform(1.3, 1.6)  # ralentissement inattendu
            obs = max(0.75, min(2.0, obs))
            lvl, _ = STATE.segment_level(seg)
            BUS.publish("traffic.sensor.speed", {
                "segment": seg, "where": seg_label(seg), "observed_vs_predicted": round(obs, 3),
                "speed_kmh": round(net.MODES["petit_taxi"]["speed"] / max(0.8, lvl * obs), 1)},
                source="Capteurs de trafic")

    def _weather(self):
        r = STATE.rain
        if r < 0.05:
            r = random.choice([0, 0, 0, 0, 0.3])
        else:
            r = max(0, min(1, r + random.choice([-0.3, -0.2, 0, 0.1])))
        if abs(r - STATE.rain) > 0.01:
            set_weather(r)

    def _random_incident(self):
        kind = random.choice(["accident", "accident", "travaux", "panne_bus", "evenement"])
        seg = random.choice(net.ROAD_SEGMENTS)
        report_incident(kind, seg, minutes=random.randint(4, 10), source="Signalement usager")

    def _expire(self):
        now = time.time()
        for iid, inc in list(STATE.incidents.items()):
            if inc["expires_ts"] <= now:
                clear_incident(iid, source="Fin automatique")

    def run(self):
        set_weather(0.0)
        while self.running:
            t0 = time.time()
            try:
                for b in self.fleet:
                    self._bus_tick(b)
                if self.tick % 3 == 0:
                    self._sensors()
                if self.tick % 120 == 60:
                    self._weather()
                if self.tick > 20 and random.random() < 1 / 200 and len(STATE.incidents) < 4:
                    self._random_incident()
                if self.tick % 5 == 0:
                    self._expire()
                if self.tick % 2 == 0:
                    BUS.broadcast("snapshot", STATE.snapshot())
            except Exception as exc:
                print("[Simulateur]", exc)
            self.tick += 1
            time.sleep(max(0.05, 1.0 - (time.time() - t0)))


_SIM = None


def start_simulation():
    global _SIM
    if _SIM is None:
        _SIM = Simulator()
        _SIM.start()
    return _SIM
