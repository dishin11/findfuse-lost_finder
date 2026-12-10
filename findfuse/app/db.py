"""SQLite storage: schema, connection helper and demo seed data."""
import base64
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from .config import DB_PATH, SEED_ON_START

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    type          TEXT NOT NULL,              -- lost | found
    title         TEXT NOT NULL,
    description   TEXT DEFAULT '',
    category      TEXT DEFAULT '',
    color         TEXT DEFAULT '',
    brand         TEXT DEFAULT '',
    image         TEXT DEFAULT '',            -- data URL or path
    lat           REAL,
    lng           REAL,
    location_text TEXT DEFAULT '',
    timestamp     TEXT NOT NULL,              -- ISO 8601 (when lost / found)
    contact_name  TEXT DEFAULT '',
    contact_email TEXT DEFAULT '',
    private_notes TEXT DEFAULT '',            -- finder-only details, never shown to claimant
    status        TEXT DEFAULT 'open',        -- open|matched|verifying|verified|returned
    ai_attributes TEXT DEFAULT '{}',          -- JSON extracted by the Intake Agent
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS matches (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    lost_item_id  INTEGER NOT NULL,
    found_item_id INTEGER NOT NULL,
    confidence    REAL NOT NULL,
    reasoning     TEXT DEFAULT '',
    breakdown     TEXT DEFAULT '{}',
    plan          TEXT DEFAULT '{}',          -- pickup plan JSON from the Recovery Agent
    status        TEXT DEFAULT 'open',        -- open|verifying|verified|rejected|returned
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS verifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id    INTEGER NOT NULL,
    questions   TEXT DEFAULT '[]',   -- JSON [{question, why}]
    answers     TEXT DEFAULT '[]',   -- JSON [string]
    verdict     TEXT DEFAULT '',     -- verified | uncertain | rejected
    score       REAL DEFAULT 0,
    reasoning   TEXT DEFAULT '',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activity (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id    INTEGER,
    match_id   INTEGER,
    agent      TEXT NOT NULL,
    action     TEXT NOT NULL,
    result     TEXT DEFAULT '',
    level      TEXT DEFAULT 'info',  -- info | success | warn | error
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id   INTEGER NOT NULL,
    sender     TEXT NOT NULL,           -- owner | finder | agent
    body       TEXT NOT NULL,
    meta       TEXT DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id   INTEGER,
    item_id    INTEGER,
    recipient  TEXT DEFAULT '',
    channel    TEXT DEFAULT 'in-app',
    message    TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def hours_ago(h: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=h)).replace(
        microsecond=0
    ).isoformat()


@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def row_to_dict(row) -> dict:
    if row is None:
        return None
    d = dict(row)
    for key in ("ai_attributes", "breakdown", "plan", "questions", "answers", "meta"):
        if key in d and isinstance(d[key], str):
            try:
                d[key] = json.loads(d[key])
            except (ValueError, TypeError):
                d[key] = {} if key in ("ai_attributes", "breakdown", "plan", "meta") else []
    return d


def init_db() -> None:
    with get_db() as db:
        db.executescript(SCHEMA)
    if SEED_ON_START:
        seed_if_empty()


# ---------------------------------------------------------------------------
# Seed data
# ---------------------------------------------------------------------------
def placeholder_image(label: str, color: str) -> str:
    """Small inline SVG used as a stand-in photo for the seed items."""
    safe = label.replace("&", "and").replace("<", "").replace(">", "")
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="640" height="480" viewBox="0 0 640 480">
  <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
    <stop offset="0%" stop-color="{color}" stop-opacity="0.95"/>
    <stop offset="100%" stop-color="#0f172a" stop-opacity="0.85"/>
  </linearGradient></defs>
  <rect width="640" height="480" fill="url(#g)"/>
  <circle cx="520" cy="90" r="130" fill="#ffffff" opacity="0.08"/>
  <circle cx="90" cy="410" r="160" fill="#ffffff" opacity="0.06"/>
  <text x="320" y="250" font-family="Helvetica,Arial,sans-serif" font-size="58"
        font-weight="700" fill="#ffffff" text-anchor="middle">{safe}</text>
  <text x="320" y="300" font-family="Helvetica,Arial,sans-serif" font-size="20"
        fill="#e2e8f0" opacity="0.85" text-anchor="middle">sample photo</text>
</svg>"""
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


SEED_ITEMS = [
    # ---- Demo partner: the FOUND black backpack the demo lost item will match
    dict(
        type="found",
        title="Black backpack found near Indiranagar Metro",
        description=(
            "Black Adidas backpack left on a bench outside Indiranagar Metro Station, "
            "Gate 2. Has a laptop sleeve, looks like a student's bag. Kept it safe with "
            "the station security cabin."
        ),
        category="bag",
        color="black",
        brand="Adidas",
        image=placeholder_image("Backpack", "#111827"),
        lat=12.9784,
        lng=77.6408,
        location_text="Indiranagar Metro Station, Gate 2, Bengaluru",
        timestamp=hours_ago(20),
        contact_name="Rhea Fernandes",
        contact_email="rhea.f@example.com",
        private_notes=(
            "A yellow smiley-face sticker is stuck on the front pocket. Inside there is a "
            "red steel water bottle, a Casio calculator and a printed Physics notes bundle. "
            "The name 'Rhea Fernandes' is written in blue ink on the inner lining tag. The "
            "left strap has a frayed black thread stitched twice."
        ),
        ai_attributes=dict(
            category="bag", color="black", brand="Adidas", material="nylon/polyester",
            distinctive_marks="laptop sleeve, worn strap", size="medium (~25L)",
        ),
    ),
    # ---- Pair 1: blue iPhone 13 (New Delhi)
    dict(
        type="lost",
        title="Blue iPhone 13 lost in Connaught Place",
        description="Blue iPhone 13, clear case, dropped somewhere near Central Park.",
        category="phone",
        color="blue",
        brand="Apple",
        image=placeholder_image("iPhone 13", "#1d4ed8"),
        lat=28.6315,
        lng=77.2167,
        location_text="Connaught Place Inner Circle, New Delhi",
        timestamp=hours_ago(52),
        contact_name="Aman Gupta",
        contact_email="aman.g@example.com",
        private_notes=("My lock screen wallpaper is a photo of my golden retriever, and there is a "
                       "metro card tucked inside the clear case."),
        ai_attributes=dict(category="phone", color="blue", brand="Apple",
                           material="glass/metal", distinctive_marks="clear case",
                           size="6.1 inch"),
    ),
    dict(
        type="found",
        title="Blue iPhone found near CP Central Park",
        description="Blue iPhone with a transparent case, screen cracked at the top corner. "
                    "Battery dead. Handed to park gate security.",
        category="phone",
        color="blue",
        brand="Apple",
        image=placeholder_image("Phone", "#1e40af"),
        lat=28.6318,
        lng=77.2171,
        location_text="Connaught Place Central Park, New Delhi",
        timestamp=hours_ago(44),
        contact_name="Sana Kulkarni",
        contact_email="sana.k@example.com",
        private_notes="Lock screen shows a photo of a golden retriever. Crack runs across "
                      "the top-right corner. Inside the case there is a small metro card.",
        ai_attributes=dict(category="phone", color="blue", brand="Apple",
                           material="glass/metal", distinctive_marks="clear case, cracked corner",
                           size="6.1 inch"),
    ),
    # ---- Pair 2: red steel bottle (Mumbai)
    dict(
        type="lost",
        title="Red Milton water bottle",
        description="Red Milton steel bottle, 750 ml, left on a bench along Marine Drive.",
        category="bottle",
        color="red",
        brand="Milton",
        image=placeholder_image("Bottle", "#b91c1c"),
        lat=18.9432,
        lng=72.8235,
        location_text="Marine Drive Promenade, Mumbai",
        timestamp=hours_ago(30),
        contact_name="Priya Nair",
        contact_email="priya.n@example.com",
        private_notes=("The base of my bottle is dented and I wrote my initials PN in white marker "
                       "near the cap."),
        ai_attributes=dict(category="bottle", color="red", brand="Milton",
                           material="steel", distinctive_marks="dented base",
                           size="750 ml"),
    ),
    dict(
        type="found",
        title="Red steel bottle at Marine Drive",
        description="Found a red Milton steel water bottle on the promenade sea wall.",
        category="bottle",
        color="red",
        brand="Milton",
        image=placeholder_image("Bottle", "#991b1b"),
        lat=18.9435,
        lng=72.8238,
        location_text="Marine Drive near Nariman Point, Mumbai",
        timestamp=hours_ago(26),
        contact_name="Karan Shetty",
        contact_email="karan.s@example.com",
        private_notes="The base of the bottle is dented and there is a small 'PN' written "
                      "with white marker near the cap. A green rubber band is around it.",
        ai_attributes=dict(category="bottle", color="red", brand="Milton",
                           material="steel", distinctive_marks="dented base",
                           size="750 ml"),
    ),
    # ---- Singles across India
    dict(
        type="lost",
        title="Brown leather wallet",
        description="Brown leather wallet with two cards and about 500 rupees. Lost at a cafe.",
        category="wallet",
        color="brown",
        brand="",
        image=placeholder_image("Wallet", "#78350f"),
        lat=17.3616,
        lng=78.4747,
        location_text="Charminar / Laad Bazaar, Hyderabad",
        timestamp=hours_ago(70),
        contact_name="Dev Patel",
        contact_email="dev.p@example.com",
        private_notes=("A bus pass with my photo sits in the first slot, and behind it is a small "
                       "photo of my dog."),
        ai_attributes=dict(category="wallet", color="brown", brand="unknown",
                           material="leather", distinctive_marks="stitched edges",
                           size="bi-fold"),
    ),
    dict(
        type="found",
        title="Bunch of keys with blue keychain",
        description="Three keys on a blue plastic keychain, found on a gym bench.",
        category="keys",
        color="silver",
        brand="",
        image=placeholder_image("Keys", "#64748b"),
        lat=18.5236,
        lng=73.8415,
        location_text="FC Road, Shivajinagar, Pune",
        timestamp=hours_ago(12),
        contact_name="Neha Joshi",
        contact_email="neha.j@example.com",
        private_notes="The keychain has a small blue dolphin charm and one key has a "
                      "green cap on its head.",
        ai_attributes=dict(category="keys", color="silver", brand="unknown",
                           material="metal", distinctive_marks="blue keychain",
                           size="3 keys"),
    ),
    dict(
        type="lost",
        title="White AirPods case",
        description="White AirPods charging case with one earbud missing. Left at a bus stop.",
        category="electronics",
        color="white",
        brand="Apple",
        image=placeholder_image("AirPods", "#e5e7eb"),
        lat=13.0418,
        lng=80.2341,
        location_text="T. Nagar Bus Terminus, Chennai",
        timestamp=hours_ago(96),
        contact_name="Rahul Menon",
        contact_email="rahul.m@example.com",
        private_notes=("The left earbud is missing and there is a tiny scratch on the hinge of the "
                       "case."),
        ai_attributes=dict(category="electronics", color="white", brand="Apple",
                           material="plastic", distinctive_marks="one earbud missing",
                           size="small"),
    ),
    dict(
        type="found",
        title="Grey folding umbrella",
        description="Grey folding umbrella with a wooden handle, left near the metro exit.",
        category="other",
        color="grey",
        brand="",
        image=placeholder_image("Umbrella", "#475569"),
        lat=22.5535,
        lng=88.3526,
        location_text="Park Street Metro Station, Kolkata",
        timestamp=hours_ago(8),
        contact_name="Imran Shaikh",
        contact_email="imran.s@example.com",
        private_notes="One rib is bent and the handle has a small crack near the base.",
        ai_attributes=dict(category="other", color="grey", brand="unknown",
                           material="polyester/metal", distinctive_marks="wooden handle",
                           size="folding"),
    ),
    dict(
        type="lost",
        title="Black-framed spectacles",
        description="Black rectangular spectacles in a maroon cloth pouch, lost near the market.",
        category="other",
        color="black",
        brand="Lenskart",
        image=placeholder_image("Spectacles", "#1f2937"),
        lat=26.9154,
        lng=75.8055,
        location_text="MI Road near Panch Batti, Jaipur",
        timestamp=hours_ago(120),
        contact_name="Meera Iyer",
        contact_email="meera.i@example.com",
        private_notes=("The left arm is loose and there is a small chip on the right lens."),
        ai_attributes=dict(category="other", color="black", brand="Lenskart",
                           material="plastic", distinctive_marks="maroon pouch",
                           size="rectangular"),
    ),
]


def seed_if_empty() -> None:
    with get_db() as db:
        count = db.execute("SELECT COUNT(*) AS c FROM items").fetchone()["c"]
        if count:
            return
        created = now_iso()
        for item in SEED_ITEMS:
            db.execute(
                """INSERT INTO items (type, title, description, category, color, brand, image,
                       lat, lng, location_text, timestamp, contact_name, contact_email,
                       private_notes, status, ai_attributes, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    item["type"], item["title"], item["description"], item["category"],
                    item["color"], item["brand"], item["image"], item["lat"], item["lng"],
                    item["location_text"], item["timestamp"], item["contact_name"],
                    item["contact_email"], item.get("private_notes", ""), "open",
                    json.dumps(item.get("ai_attributes", {})), created,
                ),
            )
        db.execute(
            """INSERT INTO activity (item_id, agent, action, result, level, created_at)
               VALUES (?,?,?,?,?,?)""",
            (None, "System", "Database seeded",
             f"{len(SEED_ITEMS)} sample items loaded for the demo", "info", created),
        )
