"""
Wasla Oujda — Plateforme de routage prédictif multimodal en temps réel.

Lancement :  python app.py   puis ouvrir http://localhost:5000
"""
import json
import os
import queue
import threading
import uuid
from datetime import datetime
from functools import wraps

from flask import (Flask, Response, abort, flash, jsonify, redirect, render_template, request, session,
                   stream_with_context, url_for)

from core import db, evaluation
from core import network as net
from core.ai import MODEL, ZONES
from core.events import (BUS, CONSUMERS, INCIDENT_TYPES, STATE, TOPICS, clear_incident, rain_label, report_incident,
                         seg_label, set_weather, start_simulation)
from core.routing import PROFILES, best_departure, explain, plan_alternatives

app = Flask(__name__)
app.secret_key = os.environ.get("WASLA_SECRET", "wasla-oujda-dev-secret")

DAYS = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]
ZONE_LABELS = {"centre": "Centre-ville", "universitaire": "Pôle universitaire", "industriel": "Zone industrielle",
               "residentiel": "Quartiers résidentiels", "peripherie": "Périphérie"}


# ----------------------------------------------------------------------------
_BOOTED = []


def boot():
    if _BOOTED:
        return
    _BOOTED.append(True)
    db.init_db()
    print("⏳ Chargement / entraînement du modèle IA…")
    MODEL.load_or_train()
    print(f"✅ Modèle prêt (R² = {MODEL.metrics['r2']:.2f})")
    start_simulation()
    threading.Thread(target=evaluation.run, daemon=True).start()


def login_required(role=None):
    def deco(f):
        @wraps(f)
        def inner(*a, **kw):
            if "user" not in session:
                return redirect(url_for("login", next=request.path))
            if role and session.get("role") != role:
                abort(403)
            return f(*a, **kw)
        return inner
    return deco


@app.context_processor
def inject():
    return {
        "me": {"username": session.get("user"), "role": session.get("role"), "name": session.get("name")},
        "places": net.places_list(), "now": datetime.now(), "nav": request.endpoint,
        "rain_label": rain_label(STATE.rain),
    }


def network_json():
    return json.dumps({"places": net.places_list(), "lines": net.lines_list(),
                       "modes": {k: {"label": v["label"], "color": v["color"], "icon": v["icon"]}
                                 for k, v in net.MODES.items()},
                       "center": net.CITY_CENTER}, ensure_ascii=False)


# ----------------------------------------------------------------------------
# Authentification
# ----------------------------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = db.check_login(request.form.get("username", ""), request.form.get("password", ""))
        if u:
            session.update(user=u["username"], role=u["role"], name=u["full_name"])
            return redirect(request.args.get("next") or url_for("home"))
        flash("Identifiant ou mot de passe incorrect.", "error")
    return render_template("login.html")


@app.route("/demo/<role>")
def demo_login(role):
    users = {r: (u, n) for u, _p, r, n in db.DEMO_USERS}
    if role not in users:
        abort(404)
    session.update(user=users[role][0], role=role, name=users[role][1])
    return redirect(url_for("home"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def home():
    if "user" not in session:
        return redirect(url_for("login"))
    return redirect(url_for("ops") if session["role"] == "operateur" else url_for("accueil"))


# ----------------------------------------------------------------------------
# Espace usager
# ----------------------------------------------------------------------------
@app.route("/accueil")
@login_required()
def accueil():
    now = datetime.now()
    hours, center = MODEL.forecast_day("centre", now.weekday(), STATE.rain)
    _, univ = MODEL.forecast_day("universitaire", now.weekday(), STATE.rain)
    return render_template("accueil.html", network=network_json(), trips=db.trips(session["user"], 5),
                           forecast={"hours": hours, "centre": center, "univ": univ,
                                     "now": now.hour + now.minute / 60})


@app.route("/trajet")
@login_required()
def trajet():
    o, d = request.args.get("o"), request.args.get("d")
    profile = request.args.get("profile", "equilibre")
    if profile not in PROFILES:
        profile = "equilibre"
    modes = request.args.getlist("m") or list(net.MODES)
    modes = [m for m in modes if m in net.MODES]
    max_walk = float(request.args.get("walk", 1.2))
    when = request.args.get("when", "")
    try:
        depart = datetime.strptime(when, "%Y-%m-%dT%H:%M") if when else datetime.now()
    except ValueError:
        depart = datetime.now()
    ctx = {"o": o, "d": d, "profile": profile, "modes": modes, "walk": max_walk, "when": when,
           "profiles": PROFILES, "all_modes": net.MODES, "network": network_json(), "results": None}
    if o and d and o in net.PLACES and d in net.PLACES:
        if o == d:
            flash("Le départ et l'arrivée sont identiques.", "error")
            return render_template("trajet.html", **ctx)
        BUS.publish("trip.requested", {"user": session["user"], "from": net.name(o), "to": net.name(d),
                                       "depart": depart.strftime("%H:%M"), "profile": PROFILES[profile]["label"]},
                    source="Application usager")
        results = plan_alternatives(o, d, STATE, depart, profile, modes, max_walk)
        if not results:
            flash("Aucun itinéraire trouvé avec ces critères. Autorisez plus de modes ou de marche.", "error")
            return render_template("trajet.html", **ctx)
        best = results[0]
        BUS.publish("route.computed", {"user": session["user"], "from": best["origin_name"], "to": best["dest_name"],
                                       "duration": best["duration"], "modes": [net.MODES[m]["label"] for m in best["modes"]]},
                    source="Moteur de routage")
        trip_id = uuid.uuid4().hex[:8]
        with STATE.lock:
            STATE.watches[trip_id] = {"user": session["user"], "segments": set(best["segments"]),
                                      "origin": best["origin_name"], "dest": best["dest_name"],
                                      "created": datetime.now().timestamp(), "url": request.full_path}
        db.save_trip(session["user"], best, profile)
        for r in results:
            r["reasons"] = explain(r, STATE)
        ctx.update(results=results, trip_id=trip_id,
                   departures=best_departure(o, d, STATE, depart, profile, modes, max_walk),
                   results_json=json.dumps(results, ensure_ascii=False))
    return render_template("trajet.html", **ctx)


@app.route("/carte")
@login_required()
def carte():
    return render_template("carte.html", network=network_json(), incident_types=INCIDENT_TYPES,
                           segments=[(s, seg_label(s)) for s in net.ROAD_SEGMENTS])


@app.route("/signaler", methods=["POST"])
@login_required()
def signaler():
    kind, seg = request.form.get("type"), request.form.get("segment")
    if kind in INCIDENT_TYPES and seg in net.ROAD_SEGMENTS:
        src = "Opérateur" if session["role"] == "operateur" else "Signalement usager"
        inc = report_incident(kind, seg, source=src)
        flash(f"{inc['icon']} {inc['label']} publié sur {inc['where']}.", "ok")
    return redirect(request.referrer or url_for("carte"))


@app.route("/mes-trajets")
@login_required()
def mes_trajets():
    return render_template("mes_trajets.html", trips=db.trips(session["user"]), profiles=PROFILES)


# ----------------------------------------------------------------------------
# Espace opérateur
# ----------------------------------------------------------------------------
@app.route("/ops")
@login_required("operateur")
def ops():
    with STATE.lock:
        watches = [{"id": k, **{x: v[x] for x in ("user", "origin", "dest")}, "segments": sorted(v["segments"])}
                   for k, v in STATE.watches.items()]
    return render_template("ops.html", network=network_json(), incident_types=INCIDENT_TYPES,
                           segments=[(s, seg_label(s)) for s in net.ROAD_SEGMENTS], watches=watches[-6:],
                           alerts=list(STATE.alerts)[:8])


@app.route("/ops/incident", methods=["POST"])
@login_required("operateur")
def ops_incident():
    kind, seg = request.form.get("type"), request.form.get("segment")
    if kind in INCIDENT_TYPES and seg in net.ROAD_SEGMENTS:
        mins = int(request.form.get("minutes") or INCIDENT_TYPES[kind]["minutes"])
        inc = report_incident(kind, seg, minutes=mins)
        flash(f"{inc['icon']} {inc['id']} publié sur le topic incident.reported.", "ok")
    return redirect(request.referrer or url_for("ops"))


@app.route("/ops/incident/<iid>/clear", methods=["POST"])
@login_required("operateur")
def ops_clear(iid):
    clear_incident(iid)
    flash(f"{iid} clôturé (topic incident.cleared).", "ok")
    return redirect(request.referrer or url_for("ops"))


@app.route("/ops/meteo", methods=["POST"])
@login_required("operateur")
def ops_meteo():
    rain = max(0.0, min(1.0, float(request.form.get("rain", 0))))
    set_weather(rain, source="Opérateur (météo)")
    flash(f"Météo publiée : {rain_label(rain)}.", "ok")
    return redirect(request.referrer or url_for("ops"))


@app.route("/ops/ia")
@login_required("operateur")
def ops_ia():
    now = datetime.now()
    wd = int(request.args.get("day", now.weekday()))
    rain = float(request.args.get("rain", 0))
    series = {}
    hours = None
    for z in ZONES:
        hours, vals = MODEL.forecast_day(z, wd, rain)
        series[ZONE_LABELS[z]] = [round(v, 3) for v in vals]
    return render_template("ops_ia.html", metrics=MODEL.metrics, importance=MODEL.importance, hours=hours,
                           series=series, day=wd, rain=rain, days=DAYS, zones=ZONE_LABELS)


@app.route("/ops/architecture")
@login_required("operateur")
def ops_architecture():
    return render_template("ops_eda.html", topics=TOPICS, consumers=CONSUMERS, segments=net.ROAD_SEGMENTS)


@app.route("/ops/demo-chaine", methods=["POST"])
@login_required("operateur")
def ops_demo_chain():
    with STATE.lock:
        watched = [s for w in STATE.watches.values() for s in w["segments"]]
    import random
    seg = random.choice(watched or net.ROAD_SEGMENTS)
    inc = report_incident("accident", seg, minutes=6)
    flash(f"Démo : {inc['icon']} accident publié sur {inc['where']}. Suivez la chaîne d'événements ci-dessous.", "ok")
    return redirect(url_for("ops_architecture"))


@app.route("/ops/evaluation")
@login_required("operateur")
def ops_evaluation():
    return render_template("ops_eval.html", ev=evaluation.run())


# ----------------------------------------------------------------------------
# API JSON + flux temps réel
# ----------------------------------------------------------------------------
@app.route("/api/snapshot")
@login_required()
def api_snapshot():
    return jsonify(STATE.snapshot())


@app.route("/api/stats")
@login_required()
def api_stats():
    s = BUS.stats()
    s["log"] = list(BUS.log)[-25:][::-1]
    s["incidents"] = len(STATE.incidents)
    s["alerts"] = len(STATE.alerts)
    s["watches"] = len(STATE.watches)
    s["prediction_version"] = STATE.prediction_version
    return jsonify(s)


@app.route("/api/predict")
@login_required()
def api_predict():
    h = float(request.args.get("hour", 8))
    wd = int(request.args.get("day", 0))
    z = request.args.get("zone", "centre")
    rain = float(request.args.get("rain", 0))
    ev = int(request.args.get("event", 0))
    if z not in ZONES:
        z = "centre"
    f = MODEL.predict(h, wd, rain, z, 0, ev, 1)
    sd = MODEL.resid_sd.get(z, 0.08)
    return jsonify({"factor": round(f, 3), "low": round(f - 1.64 * sd, 3), "high": round(f + 1.64 * sd, 3)})


@app.route("/stream")
@login_required()
def stream():
    user = session["user"]
    q = BUS.listen()

    def gen():
        try:
            yield "retry: 3000\n\n"
            yield "data: " + json.dumps({"kind": "snapshot", "data": STATE.snapshot()}, ensure_ascii=False) + "\n\n"
            while True:
                try:
                    msg = q.get(timeout=15)
                except queue.Empty:
                    yield ": ping\n\n"
                    continue
                if '"route.alert"' in msg and f'"user": "{user}"' not in msg:
                    continue
                yield f"data: {msg}\n\n"
        finally:
            BUS.unlisten(q)

    return Response(stream_with_context(gen()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403, msg="Cette page est réservée au centre de régulation."), 403


@app.errorhandler(404)
def notfound(_e):
    return render_template("error.html", code=404, msg="Page introuvable."), 404


if __name__ == "__main__":
    boot()
    port = int(os.environ.get("PORT", 5000))
    print(f"🚌 Wasla Oujda : http://localhost:{port}")
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True, use_reloader=False)
