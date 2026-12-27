"""
Réseau de transport multimodal d'Oujda (prototype).

Coordonnées approximatives des lieux, lignes de bus et corridors de grands
taxis SIMULÉS pour le prototype. Tous ces paramètres sont modifiables ici.
"""
import math

# --------------------------------------------------------------------------
# Lieux (nœuds du graphe)  id: (nom, lat, lon, zone)
# --------------------------------------------------------------------------
PLACES = {
    "centre":     ("Place du 16 Août (Centre-ville)", 34.6826, -1.9087, "centre"),
    "medina":     ("Bab Sidi Abdelouahab (Médina)",   34.6843, -1.9045, "centre"),
    "oncf":       ("Gare ONCF Oujda",                  34.6797, -1.9213, "centre"),
    "routiere":   ("Gare routière",                    34.6896, -1.8998, "centre"),
    "farabi":     ("Hôpital Al Farabi",                34.6872, -1.9158, "centre"),
    "lallaaicha": ("Parc Lalla Aïcha",                 34.6795, -1.9045, "centre"),
    "stade":      ("Stade d'Honneur",                  34.6740, -1.9020, "residentiel"),
    "qods":       ("Hay Al Qods",                      34.6627, -1.8889, "residentiel"),
    "univ":       ("Université Mohammed Premier",      34.6547, -1.8976, "universitaire"),
    "est":        ("EST Oujda",                        34.6503, -1.8946, "universitaire"),
    "chu":        ("CHU Mohammed VI",                  34.6451, -1.8789, "universitaire"),
    "sidiyahya":  ("Sidi Yahya",                       34.6571, -1.8661, "residentiel"),
    "lazaret":    ("Lazaret",                          34.6934, -1.8826, "residentiel"),
    "andalous":   ("Hay Andalous",                     34.6995, -1.9183, "residentiel"),
    "sidimaafa":  ("Sidi Maafa",                       34.6612, -1.9354, "peripherie"),
    "marjane":    ("Marjane Oujda",                    34.6702, -1.9302, "peripherie"),
    "industriel": ("Quartier Industriel",              34.6985, -1.9030, "industriel"),
    "technopole": ("Technopole Oujda",                 34.7203, -1.8665, "industriel"),
    "aeroport":   ("Aéroport Oujda-Angads",            34.7872, -1.9240, "peripherie"),
}

CITY_CENTER = (34.6800, -1.9020)

# --------------------------------------------------------------------------
# Lignes de bus (simulées)
# --------------------------------------------------------------------------
BUS_LINES = {
    "L1": {"name": "Ligne 1 · Gare ONCF ↔ Lazaret", "color": "#00A99D", "headway": 12,
           "stops": ["oncf", "farabi", "centre", "medina", "routiere", "lazaret"]},
    "L2": {"name": "Ligne 2 · Centre ↔ EST", "color": "#2E86DE", "headway": 10,
           "stops": ["centre", "lallaaicha", "stade", "qods", "univ", "est"]},
    "L3": {"name": "Ligne 3 · Sidi Maafa ↔ Sidi Yahya", "color": "#8E44AD", "headway": 15,
           "stops": ["sidimaafa", "marjane", "oncf", "centre", "lallaaicha", "qods", "sidiyahya"]},
    "L4": {"name": "Ligne 4 · Hay Andalous ↔ CHU", "color": "#16A085", "headway": 15,
           "stops": ["andalous", "farabi", "centre", "lallaaicha", "univ", "chu"]},
    "L5": {"name": "Ligne 5 · Qu. Industriel ↔ Sidi Yahya", "color": "#D35400", "headway": 15,
           "stops": ["industriel", "routiere", "medina", "centre", "stade", "sidiyahya"]},
    "L6": {"name": "Ligne 6 · Centre ↔ Technopole", "color": "#C0392B", "headway": 20,
           "stops": ["centre", "routiere", "lazaret", "technopole"]},
}

# Corridors de grands taxis (départ quand le taxi est plein)
GRAND_TAXI = [
    ("centre", "aeroport"), ("centre", "sidiyahya"), ("routiere", "technopole"),
    ("centre", "chu"), ("oncf", "sidimaafa"), ("routiere", "aeroport"),
]

# --------------------------------------------------------------------------
# Paramètres des modes (vitesses en km/h en circulation fluide)
# Tarifs INDICATIFS, à ajuster selon les tarifs réels.
# --------------------------------------------------------------------------
MODES = {
    "walk":        {"label": "Marche",      "icon": "🚶", "color": "#E4572E", "speed": 4.8, "detour": 1.20},
    "bus":         {"label": "Bus",         "icon": "🚌", "color": "#00A99D", "speed": 19,  "detour": 1.30},
    "petit_taxi":  {"label": "Petit taxi",  "icon": "🚕", "color": "#F2A900", "speed": 27,  "detour": 1.30},
    "grand_taxi":  {"label": "Grand taxi",  "icon": "🚖", "color": "#6C5CE7", "speed": 34,  "detour": 1.25},
}
FARES = {"bus": 4.0, "petit_taxi_base": 7.0, "petit_taxi_km": 2.0, "grand_taxi": 6.0}
CO2_G_PER_KM = {"walk": 0, "bus": 70, "petit_taxi": 150, "grand_taxi": 110}  # par passager, ordre de grandeur
MAX_WALK_KM = 1.6
TRANSFER_PENALTY_MIN = 2.0


def haversine_km(a, b):
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    d = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(d))


def coord(pid):
    p = PLACES[pid]
    return (p[1], p[2])


def name(pid):
    return PLACES[pid][0]


def zone(pid):
    return PLACES[pid][3]


ZONE_RANK = {"centre": 4, "universitaire": 3, "industriel": 2, "residentiel": 1, "peripherie": 0}


def edge_zone(a, b):
    za, zb = zone(a), zone(b)
    return za if ZONE_RANK[za] >= ZONE_RANK[zb] else zb


def edge_key(a, b):
    """Clé non orientée d'un tronçon de voirie."""
    return "|".join(sorted((a, b)))


def build_edges():
    """Construit la liste des arêtes multimodales.

    Chaque arête : dict(src, dst, mode, km, line?)
    """
    edges = []
    # Bus : arrêts consécutifs dans les deux sens
    for lid, line in BUS_LINES.items():
        s = line["stops"]
        for i in range(len(s) - 1):
            for a, b in ((s[i], s[i + 1]), (s[i + 1], s[i])):
                km = haversine_km(coord(a), coord(b)) * MODES["bus"]["detour"]
                edges.append({"src": a, "dst": b, "mode": "bus", "km": km, "line": lid})
    # Grand taxi
    for a, b in GRAND_TAXI:
        for x, y in ((a, b), (b, a)):
            km = haversine_km(coord(x), coord(y)) * MODES["grand_taxi"]["detour"]
            edges.append({"src": x, "dst": y, "mode": "grand_taxi", "km": km})
    ids = list(PLACES)
    for a in ids:
        for b in ids:
            if a == b:
                continue
            d = haversine_km(coord(a), coord(b))
            # Petit taxi : périmètre urbain (pas l'aéroport)
            if "aeroport" not in (a, b):
                edges.append({"src": a, "dst": b, "mode": "petit_taxi", "km": d * MODES["petit_taxi"]["detour"]})
            # Marche : lieux proches
            if d * MODES["walk"]["detour"] <= MAX_WALK_KM:
                edges.append({"src": a, "dst": b, "mode": "walk", "km": d * MODES["walk"]["detour"]})
    return edges


EDGES = build_edges()

# Tronçons de voirie (pour la carte de congestion) : paires uniques utilisées par bus/grand taxi
ROAD_SEGMENTS = sorted({edge_key(e["src"], e["dst"]) for e in EDGES if e["mode"] in ("bus", "grand_taxi")})


# ----------------------------------------------------------------------------
# Géométrie : quels tronçons de voirie « couvre » une arête ?
# ----------------------------------------------------------------------------
def _xy(p):
    return (p[1] * 91.3, p[0] * 111.0)  # km approx. à la latitude d'Oujda


def _pt_seg_dist(p, a, b):
    px, py = _xy(p)
    ax, ay = _xy(a)
    bx, by = _xy(b)
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0 if L == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / L))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _segment_mid(seg):
    a, b = seg.split("|")
    ca, cb = coord(a), coord(b)
    return ((ca[0] + cb[0]) / 2, (ca[1] + cb[1]) / 2)


SEG_MID = {s: _segment_mid(s) for s in ROAD_SEGMENTS}


def _cover(e):
    if e["mode"] in ("bus", "grand_taxi"):
        return [edge_key(e["src"], e["dst"])]
    if e["mode"] == "walk":
        return []
    a, b = coord(e["src"]), coord(e["dst"])
    return [s for s, m in SEG_MID.items() if _pt_seg_dist(m, a, b) < 0.45]


for _e in EDGES:
    _e["cover"] = _cover(_e)
    _e["zone"] = edge_zone(_e["src"], _e["dst"])


def places_list():
    return [{"id": k, "name": v[0], "lat": v[1], "lon": v[2], "zone": v[3]} for k, v in PLACES.items()]


def lines_list():
    out = []
    for lid, l in BUS_LINES.items():
        out.append({"id": lid, "name": l["name"], "color": l["color"], "headway": l["headway"],
                    "stops": l["stops"], "coords": [coord(s) for s in l["stops"]]})
    return out
