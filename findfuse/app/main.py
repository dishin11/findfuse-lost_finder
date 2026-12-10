"""
FindFuse - FastAPI backend.

Run:  uvicorn app.main:app --reload --port 8000
Docs: http://localhost:8000/docs
"""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator

from . import agents, prompts
from .ai import LAST_ERROR
from .config import GEMINI_MODEL, MIN_MATCH_CONFIDENCE, ai_enabled
from .db import get_db, init_db, now_iso, placeholder_image, row_to_dict

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

app = FastAPI(title="FindFuse", version="1.0.0")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@app.on_event("startup")
def _startup() -> None:
    init_db()
    logging.getLogger("findit").info(
        "FindFuse ready | AI: %s | model: %s",
        "Gemini" if ai_enabled() else "local fallback (no GEMINI_API_KEY)",
        GEMINI_MODEL,
    )


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class ItemCreate(BaseModel):
    type: Literal["lost", "found"]
    title: str = Field(min_length=3, max_length=140)
    description: str = ""
    category: str = ""
    color: str = ""
    brand: str = ""
    image: str = ""
    lat: Optional[float] = None
    lng: Optional[float] = None
    location_text: str = ""
    timestamp: Optional[str] = None
    contact_name: str = Field(min_length=1, max_length=80)
    contact_email: str = Field(min_length=3, max_length=120)
    private_notes: str = ""

    @field_validator("title", "contact_name", "contact_email")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Field cannot be blank")
        return s

    @field_validator("lat")
    @classmethod
    def _valid_lat(cls, v: Optional[float]) -> Optional[float]:
        if v is None:
            return None
        if not math.isfinite(v) or v < -90 or v > 90:
            raise ValueError("lat must be between -90 and 90")
        return v

    @field_validator("lng")
    @classmethod
    def _valid_lng(cls, v: Optional[float]) -> Optional[float]:
        if v is None:
            return None
        if not math.isfinite(v) or v < -180 or v > 180:
            raise ValueError("lng must be between -180 and 180")
        return v

    @model_validator(mode="after")
    def _coords_pair(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError("lat and lng must both be provided together")
        return self


class AnswerIn(BaseModel):
    answers: list[str]


class MessageIn(BaseModel):
    sender: Literal["owner", "finder"] = "owner"
    body: str = Field(min_length=1, max_length=1000)


class LocateIn(BaseModel):
    query: str = Field(min_length=2, max_length=200)
    lat: Optional[float] = None
    lng: Optional[float] = None

    @field_validator("query")
    @classmethod
    def _query_not_blank(cls, v: str) -> str:
        s = v.strip()
        if len(s) < 2:
            raise ValueError("Location clue must be at least 2 characters")
        return s


class AssistantIn(BaseModel):
    message: str = Field(min_length=1, max_length=600)
    history: list[dict] = []
    route: str = "#/home"

    @field_validator("message")
    @classmethod
    def _msg_not_blank(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Message cannot be blank")
        return s


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def fetch_item(item_id: int) -> dict:
    with get_db() as db:
        row = db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    item = row_to_dict(row)
    if not item:
        raise HTTPException(404, f"Item {item_id} not found")
    return item


def public_item(item: dict) -> dict:
    """Strip the private notes before sending an item to the browser."""
    safe = dict(item)
    safe.pop("private_notes", None)
    safe["has_secret"] = bool((item.get("private_notes") or "").strip())
    return safe


def match_rows_for_item(item_id: int) -> list[dict]:
    with get_db() as db:
        rows = db.execute(
            """SELECT m.*, l.title AS lost_title, f.title AS found_title
               FROM matches m
               JOIN items l ON l.id = m.lost_item_id
               JOIN items f ON f.id = m.found_item_id
               WHERE m.lost_item_id = ? OR m.found_item_id = ?
               ORDER BY m.confidence DESC""",
            (item_id, item_id),
        ).fetchall()
        out = []
        for r in rows:
            m = row_to_dict(r)
            other_id = m["found_item_id"] if m["lost_item_id"] == item_id else m["lost_item_id"]
            other = db.execute("SELECT * FROM items WHERE id = ?", (other_id,)).fetchone()
            other_dict = row_to_dict(other)
            m["candidate"] = public_item(other_dict) if other_dict else {}
            ver = db.execute(
                "SELECT * FROM verifications WHERE match_id = ? ORDER BY id DESC LIMIT 1",
                (m["id"],),
            ).fetchone()
            m["verification"] = row_to_dict(ver)
            notes = db.execute(
                "SELECT * FROM notifications WHERE match_id = ? ORDER BY id",
                (m["id"],),
            ).fetchall()
            m["notifications"] = [row_to_dict(n) for n in notes]
            out.append(m)
    return out


def match_bundle(match_id: int) -> tuple[dict, dict, dict]:
    with get_db() as db:
        m = row_to_dict(db.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
        if not m:
            raise HTTPException(404, f"Match {match_id} not found")
        lost = row_to_dict(db.execute("SELECT * FROM items WHERE id = ?",
                                      (m["lost_item_id"],)).fetchone())
        found = row_to_dict(db.execute("SELECT * FROM items WHERE id = ?",
                                       (m["found_item_id"],)).fetchone())
    return m, lost, found


def item_payload(item_id: int) -> dict:
    item = fetch_item(item_id)
    return {
        "item": public_item(item),
        "matches": match_rows_for_item(item_id),
    }


# ---------------------------------------------------------------------------
# Config / meta
# ---------------------------------------------------------------------------
@app.get("/api/config")
def get_config() -> dict:
    return {
        "ai_enabled": ai_enabled(),
        "model": GEMINI_MODEL,
        "min_match_confidence": MIN_MATCH_CONFIDENCE,
        "mode": "gemini" if ai_enabled() else "local-fallback",
        "last_ai_error": LAST_ERROR,
    }


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "time": now_iso()}


# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------
@app.get("/api/items")
def list_items(
    type: Optional[str] = None,
    status: Optional[str] = None,
    email: Optional[str] = None,
    limit: int = 60,
) -> dict:
    sql = "SELECT * FROM items WHERE 1=1"
    params: list = []
    if type in ("lost", "found"):
        sql += " AND type = ?"
        params.append(type)
    if status:
        sql += " AND status = ?"
        params.append(status)
    if email and email.strip():
        sql += " AND LOWER(TRIM(contact_email)) = LOWER(TRIM(?))"
        params.append(email.strip())
    sql += " ORDER BY datetime(created_at) DESC, id DESC LIMIT ?"
    params.append(max(1, min(limit, 200)))
    with get_db() as db:
        rows = db.execute(sql, params).fetchall()
        counts = {
            r["type"]: r["c"] for r in db.execute(
                "SELECT type, COUNT(*) AS c FROM items GROUP BY type").fetchall()
        }
        open_count = db.execute(
            "SELECT COUNT(*) AS c FROM items WHERE status != 'returned'").fetchone()["c"]
        match_counts: dict[int, int] = {}
        for mr in db.execute("SELECT lost_item_id, found_item_id FROM matches").fetchall():
            match_counts[mr["lost_item_id"]] = match_counts.get(mr["lost_item_id"], 0) + 1
            match_counts[mr["found_item_id"]] = match_counts.get(mr["found_item_id"], 0) + 1
    out_items = []
    for r in rows:
        d = public_item(row_to_dict(r))
        d["match_count"] = match_counts.get(d["id"], 0)
        out_items.append(d)
    return {
        "items": out_items,
        "counts": {"lost": counts.get("lost", 0), "found": counts.get("found", 0),
                   "open": open_count},
    }


@app.get("/api/items/{item_id}")
def get_item(item_id: int) -> dict:
    return item_payload(item_id)


@app.post("/api/items")
async def create_item(payload: ItemCreate) -> JSONResponse:
    """Create an item, then run the Intake Agent and the Matching Agent."""
    data = payload.model_dump()
    ts = data.get("timestamp") or now_iso()
    # A lost post is only useful if the owner gives the agent something private to check.
    if data["type"] == "lost" and len((data.get("private_notes") or "").strip()) < 10:
        raise HTTPException(
            422,
            "A lost item needs one detail only the true owner would know "
            "(for example a sticker, a name written inside, or what is in a pocket).",
        )
    if not data.get("image"):
        # Give every item a photo tile so the feed never shows a broken card.
        data["image"] = placeholder_image(
            (data.get("category") or data["type"]).title(),
            "#1e3a5f" if data["type"] == "found" else "#4c1d24",
        )
    try:
        datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, "timestamp must be an ISO 8601 date/time")

    with get_db() as db:
        cur = db.execute(
            """INSERT INTO items (type, title, description, category, color, brand, image,
                   lat, lng, location_text, timestamp, contact_name, contact_email,
                   private_notes, status, ai_attributes, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (data["type"], data["title"].strip(), data["description"], data["category"],
             data["color"], data["brand"], data["image"], data["lat"], data["lng"],
             data["location_text"], ts, data["contact_name"], data["contact_email"],
             data["private_notes"], "open", "{}", now_iso()),
        )
        item_id = cur.lastrowid

    item = fetch_item(item_id)
    agents.log_activity(item_id, None, "System", "New item posted",
                        f"{item['type'].upper()} - {item['title']} by {item['contact_name']}",
                        "info")

    error = None
    try:
        await agents.intake_agent(item)
        item = fetch_item(item_id)
        await agents.matching_agent(item)
    except Exception as exc:  # noqa: BLE001 - agents must never crash the request
        error = f"{type(exc).__name__}: {exc}"
        agents.log_activity(item_id, None, "System", "Agent error", error, "error")

    body = item_payload(item_id)
    body["agent_error"] = error
    return JSONResponse(body, status_code=201)


@app.post("/api/agents/locate")
async def locate_place(payload: LocateIn) -> dict:
    """Location Agent: resolve a casual Bengaluru place description to a pin."""
    return await agents.location_agent(payload.query, payload.lat, payload.lng)


@app.post("/api/assistant/chat")
async def assistant_chat(payload: AssistantIn) -> dict:
    """Smart Detective AI Assistant across live Bengaluru items and app workflows."""
    return await agents.assistant_agent(payload.message, payload.history, payload.route)


@app.post("/api/items/{item_id}/rematch")
async def rematch(item_id: int) -> dict:
    item = fetch_item(item_id)
    agents.log_activity(item_id, None, "System", "Re-running the Matching Agent",
                        "manual re-match requested")
    try:
        await agents.matching_agent(item)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"Matching failed: {exc}")
    return item_payload(item_id)


# ---------------------------------------------------------------------------
# Matches
# ---------------------------------------------------------------------------
@app.get("/api/matches/{match_id}")
def get_match(match_id: int) -> dict:
    m, lost, found = match_bundle(match_id)
    out = item_payload(m["lost_item_id"])
    match = next((x for x in out["matches"] if x["id"] == match_id), None)
    return {"match": match, "lost_item": public_item(lost),
            "found_item": public_item(found)}


@app.post("/api/matches/{match_id}/verify")
async def start_verification(match_id: int) -> dict:
    """Verification Agent: generate (or return) the 3 ownership questions."""
    m, lost, found = match_bundle(match_id)
    with get_db() as db:
        existing = row_to_dict(db.execute(
            "SELECT * FROM verifications WHERE match_id = ? ORDER BY id DESC LIMIT 1",
            (match_id,),
        ).fetchone())
    if existing and existing.get("questions"):
        return {"verification": existing, "questions": existing["questions"],
                "engine": "cached"}
    if m.get("status") in ("verified", "returned") or (
        existing and existing.get("verdict") == "verified"
    ):
        raise HTTPException(409, "Ownership is already verified for this match")
    try:
        result = await agents.generate_questions(m, lost, found)
    except Exception as exc:  # noqa: BLE001
        agents.log_activity(lost["id"], match_id, "Verification Agent", "Question step failed",
                            f"{type(exc).__name__}: {exc}", "error")
        raise HTTPException(500, f"Could not generate questions: {exc}")
    return {"verification": {"id": result["verification_id"]},
            "questions": result["questions"], "engine": result["engine"]}


@app.post("/api/matches/{match_id}/answer")
async def answer_verification(match_id: int, payload: AnswerIn) -> dict:
    """Verification Agent: judge the claimant's answers."""
    m, lost, found = match_bundle(match_id)
    if m.get("status") == "returned":
        raise HTTPException(409, "This item has already been marked as returned")
    with get_db() as db:
        ver = row_to_dict(db.execute(
            "SELECT * FROM verifications WHERE match_id = ? ORDER BY id DESC LIMIT 1",
            (match_id,),
        ).fetchone())
    if not ver or not ver.get("questions"):
        raise HTTPException(409, "Start verification first (POST /verify)")
    if ver.get("verdict"):
        raise HTTPException(409, "Answers have already been judged for this verification")
    answers = [a.strip() for a in payload.answers][:len(ver["questions"])]
    if not any(answers):
        raise HTTPException(422, "At least one answer is required")
    while len(answers) < len(ver["questions"]):
        answers.append("")
    try:
        verdict = await agents.judge_verification(m, lost, found, ver["questions"], answers)
    except Exception as exc:  # noqa: BLE001
        agents.log_activity(lost["id"], match_id, "Verification Agent", "Verdict step failed",
                            f"{type(exc).__name__}: {exc}", "error")
        raise HTTPException(500, f"Could not judge answers: {exc}")
    return {"verdict": verdict, "match_status": verdict["verdict"]}


@app.post("/api/matches/{match_id}/recover")
async def recover(match_id: int) -> dict:
    """Notification + Recovery Agent: messages and a pickup plan."""
    m, lost, found = match_bundle(match_id)
    with get_db() as db:
        ver = row_to_dict(db.execute(
            "SELECT * FROM verifications WHERE match_id = ? ORDER BY id DESC LIMIT 1",
            (match_id,),
        ).fetchone())
    if not ver or ver.get("verdict") != "verified":
        raise HTTPException(409, "Ownership must be verified before arranging pickup")
    existing_plan = m.get("plan") or {}
    if isinstance(existing_plan, dict) and existing_plan.get("pickup_spot"):
        return {"plan": existing_plan, "match": get_match(match_id)["match"]}
    try:
        plan = await agents.recovery_agent(m, lost, found, ver.get("score") or 0)
    except Exception as exc:  # noqa: BLE001
        agents.log_activity(lost["id"], match_id, "Notification Agent", "Recovery step failed",
                            f"{type(exc).__name__}: {exc}", "error")
        raise HTTPException(500, f"Could not arrange recovery: {exc}")
    return {"plan": plan, "match": get_match(match_id)["match"]}


@app.post("/api/matches/{match_id}/return")
def complete_return(match_id: int) -> dict:
    m, lost, found = match_bundle(match_id)
    if m.get("status") == "returned":
        return {"ok": True, "status": "returned"}
    if m.get("status") != "verified":
        raise HTTPException(409, "Ownership must be verified before marking as returned")
    agents.mark_returned(m, lost, found)
    return {"ok": True, "status": "returned"}


@app.post("/api/matches/{match_id}/demo-answers")
def demo_answers(match_id: int) -> dict:
    """Hackathon helper: canned answers that fit the seeded backpack."""
    m, lost, found = match_bundle(match_id)
    with get_db() as db:
        ver = row_to_dict(db.execute(
            "SELECT * FROM verifications WHERE match_id = ? ORDER BY id DESC LIMIT 1",
            (match_id,),
        ).fetchone())
    questions = (ver or {}).get("questions") or []
    return {"answers": prompts.DEMO_ANSWERS[:max(1, len(questions) or 3)]}


# ---------------------------------------------------------------------------
# Chat between the owner and the finder (Verification Agent watches it)
# ---------------------------------------------------------------------------
def thread(match_id: int) -> list[dict]:
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM messages WHERE match_id = ? ORDER BY id", (match_id,)
        ).fetchall()
    return [row_to_dict(r) for r in rows]


@app.get("/api/matches/{match_id}/messages")
def get_messages(match_id: int) -> dict:
    match_bundle(match_id)  # 404 if the match does not exist
    return {"messages": thread(match_id)}


@app.post("/api/matches/{match_id}/messages")
async def post_message(match_id: int, payload: MessageIn) -> dict:
    m, lost, found = match_bundle(match_id)
    body = payload.body.strip()
    if not body:
        raise HTTPException(422, "Message cannot be empty")
    history = thread(match_id)
    with get_db() as db:
        db.execute(
            "INSERT INTO messages (match_id, sender, body, meta, created_at) VALUES (?,?,?,?,?)",
            (match_id, payload.sender, body, "{}", now_iso()),
        )
    agents.log_activity(
        lost["id"], match_id, "System",
        f"{'Owner' if payload.sender == 'owner' else 'Finder'} sent a chat message",
        body[:120],
    )
    if payload.sender == "owner":
        try:
            res = await agents.chat_reply(m, lost, found, body, history)
            with get_db() as db:
                db.execute(
                    """INSERT INTO messages (match_id, sender, body, meta, created_at)
                       VALUES (?,?,?,?,?)""",
                    (match_id, "agent", res["reply"],
                     json.dumps({"matched": res["matched"],
                                 "matched_count": res["matched_count"],
                                 "done": res["done"]}), now_iso()),
                )
        except Exception as exc:  # noqa: BLE001 - the chat must keep working
            agents.log_activity(lost["id"], match_id, "Verification Agent",
                                "Chat reply failed", f"{type(exc).__name__}: {exc}", "error")
    return {"messages": thread(match_id)}


@app.get("/api/matches/{match_id}/finder-brief")
def finder_brief(match_id: int) -> dict:
    """Private notes for the finder's side of the chat.
    In production this needs the finder to be signed in; here the role switch is a demo aid."""
    m, lost, found = match_bundle(match_id)
    return {"item_title": found.get("title", ""),
            "private_notes": found.get("private_notes", ""),
            "owner_name": lost.get("contact_name", ""),
            "finder_name": found.get("contact_name", "")}


@app.post("/api/matches/{match_id}/verify-chat")
async def verify_chat(match_id: int) -> dict:
    m, lost, found = match_bundle(match_id)
    owner_texts = [x["body"] for x in thread(match_id) if x["sender"] == "owner"]
    if not owner_texts:
        raise HTTPException(409, "The owner has not said anything in the chat yet")
    result = await agents.verify_from_chat(m, lost, found, owner_texts)
    return {"verdict": result}


# ---------------------------------------------------------------------------
# Activity log / notifications
# ---------------------------------------------------------------------------
@app.get("/api/activity")
def activity(item_id: Optional[int] = None, match_id: Optional[int] = None,
             limit: int = 120) -> dict:
    sql = "SELECT * FROM activity WHERE 1=1"
    params: list = []
    if item_id:
        sql += " AND (item_id = ? OR match_id IN (SELECT id FROM matches WHERE lost_item_id = ? OR found_item_id = ?))"
        params += [item_id, item_id, item_id]
    if match_id:
        sql += " AND match_id = ?"
        params.append(match_id)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(limit, 500)))
    with get_db() as db:
        rows = db.execute(sql, params).fetchall()
    return {"activity": [row_to_dict(r) for r in rows]}


@app.get("/api/notifications")
def notifications(limit: int = 50) -> dict:
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM notifications ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"notifications": [row_to_dict(r) for r in rows]}


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------
DEMO_ITEM = {
    "type": "lost",
    "title": "Black backpack lost at Indiranagar Metro",
    "description": (
        "Black Adidas backpack with a laptop sleeve, lost outside Indiranagar Metro Station "
        "Gate 2 this evening. It has a small yellow smiley sticker on the front pocket "
        "and my Physics notes inside. Please help!"
    ),
    "category": "bag",
    "color": "black",
    "brand": "Adidas",
    "lat": 12.9785,
    "lng": 77.6409,
    "location_text": "Indiranagar Metro Station, Gate 2, Bengaluru",
    "contact_name": "Demo Owner",
    "contact_email": "demo.owner@example.com",
    "private_notes": (
        "There is a yellow smiley sticker on the front pocket. Inside I keep a red steel "
        "water bottle, a Casio calculator and my Physics notes, and my name is written in "
        "blue ink on the inner tag."
    ),
    "timestamp": (datetime.now(timezone.utc) - timedelta(hours=26))
                 .replace(microsecond=0).isoformat(),
}


@app.get("/api/demo/sample")
def demo_sample() -> dict:
    """Payload the 'Run demo' button uses to auto-fill the report form."""
    return {"item": DEMO_ITEM, "answers": prompts.DEMO_ANSWERS}


@app.post("/api/demo/run")
async def demo_run() -> JSONResponse:
    payload = ItemCreate(**DEMO_ITEM)
    return await create_item(payload)


# ---------------------------------------------------------------------------
# Frontend
# ---------------------------------------------------------------------------
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.exception_handler(HTTPException)
async def http_error(_request, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
