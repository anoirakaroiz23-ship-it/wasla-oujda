"""Base de données SQLite : comptes et historique des trajets."""
import os
import sqlite3
from datetime import datetime

from werkzeug.security import check_password_hash, generate_password_hash

DB_PATH = os.environ.get("WASLA_DB", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "wasla.db"))

DEMO_USERS = [
    ("usager", "usager123", "usager", "Anoir Akaroiz"),
    ("operateur", "operateur123", "operateur", "Centre de régulation"),
]


def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            username TEXT PRIMARY KEY, password TEXT NOT NULL, role TEXT NOT NULL, full_name TEXT);
        CREATE TABLE IF NOT EXISTS trips(
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, origin TEXT, dest TEXT,
            depart TEXT, profile TEXT, duration INTEGER, cost REAL, modes TEXT, created TEXT);
        """)
        for u, p, r, n in DEMO_USERS:
            if not c.execute("SELECT 1 FROM users WHERE username=?", (u,)).fetchone():
                c.execute("INSERT INTO users VALUES(?,?,?,?)", (u, generate_password_hash(p), r, n))


def check_login(username, password):
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE username=?", (username.strip().lower(),)).fetchone()
    if row and check_password_hash(row["password"], password):
        return dict(row)
    return None


def get_user(username):
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    return dict(row) if row else None


def save_trip(username, r, profile):
    with conn() as c:
        c.execute("INSERT INTO trips(username,origin,dest,depart,profile,duration,cost,modes,created) "
                  "VALUES(?,?,?,?,?,?,?,?,?)",
                  (username, r["origin"], r["dest"], r["depart"], profile, r["duration"], r["cost"],
                   ",".join(r["modes"]), datetime.now().strftime("%Y-%m-%d %H:%M")))


def trips(username, limit=30):
    with conn() as c:
        rows = c.execute("SELECT * FROM trips WHERE username=? ORDER BY id DESC LIMIT ?", (username, limit)).fetchall()
    return [dict(r) for r in rows]


def trip_count():
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM trips").fetchone()[0]
