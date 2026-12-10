"""
The FindFuse agents.

Each agent is one async function with its own prompt (see prompts.py). Every agent
writes to the `activity` log so the timeline screen can show what happened.
Each agent tries Gemini first and falls back to a deterministic local engine when
the AI is unavailable, so the demo never breaks.
"""
from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime, timezone

from . import prompts
from .ai import gemini_json
from .config import MAX_MATCHES, MIN_MATCH_CONFIDENCE, ai_enabled
from .db import get_db, now_iso, row_to_dict

log = logging.getLogger("findit.agents")

STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "in", "on", "at", "near", "with", "for", "to",
    "is", "was", "it", "its", "this", "that", "there", "some", "from", "by", "my", "me",
    "i", "left", "lost", "found", "someone", "has", "have", "been", "very", "about",
    "around", "into", "has", "are", "be", "as", "but", "not", "no", "yes", "any",
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def log_activity(item_id=None, match_id=None, agent="System", action="", result="",
                 level="info") -> None:
    with get_db() as db:
        db.execute(
            """INSERT INTO activity (item_id, match_id, agent, action, result, level, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (item_id, match_id, agent, action, result, level, now_iso()),
        )
    log.info("[%s] %s -> %s", agent, action, result)


def tokens(text: str) -> set:
    words = re.findall(r"[a-z0-9']+", (text or "").lower())
    return {w for w in words if len(w) > 2 and w not in STOPWORDS}


def jaccard(a: set, b: set) -> float:
    """Overlap relative to the shorter set - kinder to short descriptions."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def haversine_km(lat1, lng1, lat2, lng2) -> float | None:
    if None in (lat1, lng1, lat2, lng2):
        return None
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    a = min(1.0, max(0.0, a))
    return 2 * r * math.asin(math.sqrt(a))


def _clamp(v, lo=0, hi=100) -> float:
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return float(lo)


def _color_tokens(value: str) -> list[str]:
    return [w for w in re.split(r"[^a-z]+", (value or "").lower()) if w]


def _color_score(a: str, b: str) -> float:
    ta, tb = _color_tokens(a), _color_tokens(b)
    if not ta or not tb:
        return 55.0
    if ta[0] == tb[0]:
        return 100.0
    if set(ta) & set(tb):
        return 80.0
    return 15.0


def _category_score(a: str, b: str) -> float:
    a, b = (a or "").lower().strip(), (b or "").lower().strip()
    if not a or not b:
        return 50.0
    return 100.0 if a == b else 10.0


def _brand_score(a: str, b: str) -> float:
    a, b = (a or "").lower().strip(), (b or "").lower().strip()
    if not a or not b or "unknown" in (a, b):
        return 55.0
    return 100.0 if a == b else 5.0


def _item_text(item: dict) -> str:
    attrs = item.get("ai_attributes") or {}
    if isinstance(attrs, str):
        attrs = {}
    parts = [
        item.get("title", ""), item.get("description", ""),
        attrs.get("distinctive_marks", ""), attrs.get("material", ""),
        attrs.get("size", ""), " ".join(attrs.get("search_keywords", []) or []),
    ]
    return " ".join(str(p) for p in parts if p)


def secret_check(lost_item: dict, found_item: dict) -> dict:
    """Compare the owner's declared secret with the finder's private notes.
    Both are hidden from the public listing, so agreement is strong evidence."""
    owner = tokens(lost_item.get("private_notes") or "")
    finder = tokens(found_item.get("private_notes") or "")
    shared = sorted(owner & finder)
    return {
        "owner_declared": len(owner) > 0,
        "finder_noted": len(finder) > 0,
        "shared_details": len(shared),
        "confirmed": len(shared) >= 2,
        "sample": shared[:4],
    }


def _item_attrs(item: dict) -> dict:
    attrs = item.get("ai_attributes") or {}
    return attrs if isinstance(attrs, dict) else {}


# ---------------------------------------------------------------------------
# Agent 1 - Intake Agent
# ---------------------------------------------------------------------------
CATEGORY_HINTS = {
    "bag": ["bag", "backpack", "rucksack", "sack", "luggage", "trolley"],
    "phone": ["phone", "iphone", "mobile", "samsung", "oneplus", "pixel", "redmi"],
    "wallet": ["wallet", "purse", "cardholder"],
    "keys": ["key", "keys", "keychain", "keyring"],
    "bottle": ["bottle", "flask", "sipper", "thermos"],
    "electronics": ["airpod", "earphone", "headphone", "laptop", "charger", "tablet", "earbud"],
    "clothing": ["jacket", "shirt", "hoodie", "sweater", "cap", "shoe", "helmet"],
    "documents": ["document", "certificate", "passport", "id card", "aadhar", "marksheet"],
    "jewellery": ["ring", "chain", "earring", "bracelet", "watch"],
}
COLOR_WORDS = [
    "black", "white", "blue", "red", "green", "yellow", "grey", "gray", "brown",
    "pink", "purple", "orange", "silver", "gold", "navy", "maroon", "beige",
]
BRAND_WORDS = [
    "adidas", "nike", "puma", "apple", "samsung", "oneplus", "xiaomi", "redmi",
    "milton", "cello", "borosil", "lenskart", "fastrack", "wildcraft", "skybags",
    "hp", "dell", "lenovo", "sony", "boat", "jbl", "titan", "ray-ban",
]


def _contains_word(text: str, word: str) -> bool:
    return bool(re.search(rf"\b{re.escape(word)}\b", text))


def _heuristic_intake(item: dict) -> dict:
    text = f"{item.get('title','')} {item.get('description','')}".lower()
    category = ""
    for cat, words in CATEGORY_HINTS.items():
        if any(_contains_word(text, w) for w in words):
            category = cat
            break
    colors = [c for c in COLOR_WORDS if _contains_word(text, c)]
    brands = [b for b in BRAND_WORDS if _contains_word(text, b)]
    material = ""
    for mat in ("leather", "nylon", "canvas", "steel", "plastic", "glass", "metal",
                "polyester", "denim", "wooden"):
        if _contains_word(text, mat):
            material = mat
            break
    marks = []
    for kw in ("sticker", "scratch", "crack", "dent", "stain", "tag", "strap", "zip",
               "zipper", "engrav", "mark", "broken", "frayed", "keychain", "charm"):
        if _contains_word(text, kw) or (kw == "engrav" and "engrav" in text):
            marks.append(kw)
    keywords = [w for w in sorted(tokens(text))][:10]
    user_cat = (item.get("category") or "").strip().lower()
    user_color = (item.get("color") or "").strip().lower()
    user_brand = (item.get("brand") or "").strip()
    return {
        "category": category or user_cat or "other",
        "color": ", ".join(colors) if colors else (user_color or "unknown"),
        "brand": brands[0].title() if brands else (user_brand or "unknown"),
        "material": material or "unknown",
        "distinctive_marks": ", ".join(marks) if marks else "",
        "size": "",
        "search_keywords": keywords,
        "summary": (item.get("title") or "").strip()[:140],
    }


async def intake_agent(item: dict) -> dict:
    """Extract structured attributes from the photo + text. Returns the attributes."""
    log_activity(item["id"], None, "Intake Agent", "Reading photo and description",
                 f"{item['title'][:60]} ({item['type']})")

    attributes = None
    if ai_enabled():
        attributes = await gemini_json(
            prompts.INTAKE_SYSTEM,
            prompts.INTAKE_USER.format(
                item_type=item["type"], title=item["title"],
                description=item.get("description", ""),
                location_text=item.get("location_text", ""),
                timestamp=item.get("timestamp", ""),
            ),
            image=item.get("image"),
            temperature=0.1,
        )

    used_ai = isinstance(attributes, dict) and bool(attributes)
    if not used_ai:
        attributes = _heuristic_intake(item)
        log_activity(item["id"], None, "Intake Agent", "Local extractor used",
                     "Gemini unavailable or returned bad JSON - heuristic attributes applied",
                     "warn")

    # Normalise so the UI always gets the same keys.
    for key in ("category", "color", "brand", "material", "distinctive_marks", "size",
                "summary"):
        attributes.setdefault(key, "")
        if attributes[key] is None:
            attributes[key] = ""
    if not isinstance(attributes.get("search_keywords"), list):
        attributes["search_keywords"] = []
    attributes["source"] = "gemini" if used_ai else "local"

    # Never overwrite explicit user-supplied fields with generic "unknown"/"other".
    user_cat = (item.get("category") or "").strip()
    user_col = (item.get("color") or "").strip()
    user_brand = (item.get("brand") or "").strip()
    ext_cat = (attributes.get("category") or "").strip()
    ext_col = (attributes.get("color") or "").strip()
    ext_brand = (attributes.get("brand") or "").strip()

    final_cat = user_cat if (user_cat and ext_cat.lower() in ("", "other")) else (ext_cat or user_cat)
    final_col = user_col if (user_col and ext_col.lower() in ("", "unknown")) else (ext_col or user_col)
    final_brand = user_brand if (user_brand and ext_brand.lower() in ("", "unknown")) else (ext_brand or user_brand)
    if final_cat:
        attributes["category"] = final_cat
    if final_col:
        attributes["color"] = final_col
    if final_brand:
        attributes["brand"] = final_brand

    with get_db() as db:
        db.execute(
            "UPDATE items SET ai_attributes = ?, category = ?, color = ?, brand = ? WHERE id = ?",
            (
                json.dumps(attributes),
                final_cat,
                final_col,
                final_brand,
                item["id"],
            ),
        )
    log_activity(
        item["id"], None, "Intake Agent", "Attributes extracted",
        f"category={attributes.get('category')}, color={attributes.get('color')}, "
        f"brand={attributes.get('brand')}, marks={attributes.get('distinctive_marks') or '-'} "
        f"({attributes['source']})",
        "success",
    )
    return attributes


# ---------------------------------------------------------------------------
# Agent 2 - Matching Agent
# ---------------------------------------------------------------------------
def _parse_iso_utc(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _time_score(lost_ts: str, found_ts: str) -> tuple[float, str]:
    try:
        lost = _parse_iso_utc(lost_ts)
        found = _parse_iso_utc(found_ts)
    except (ValueError, AttributeError, TypeError):
        return 50.0, "timestamps unclear"
    delta_h = (found - lost).total_seconds() / 3600.0
    if delta_h < -6:
        return 20.0, "found before it was lost"
    if delta_h < 0:
        return 55.0, "timings overlap"
    if delta_h <= 72:
        return 100.0, f"found {delta_h:.0f}h after loss"
    if delta_h <= 168:
        return 75.0, f"found {delta_h / 24:.1f} days after loss"
    if delta_h <= 336:
        return 50.0, f"found {delta_h / 24:.1f} days later"
    return 25.0, "more than two weeks apart"


def _distance_score(km: float | None) -> tuple[float, str]:
    if km is None:
        return 50.0, "location pin missing"
    if km <= 0.2:
        return 100.0, "same spot (under 200 m)"
    if km <= 5:
        return _clamp(100 * (1 - (km - 0.2) / 4.8)), f"{km:.1f} km apart"
    return 10.0, f"{km:.0f} km apart"


def _heuristic_pair(new_item: dict, cand: dict) -> tuple[float, float, str]:
    na, ca = _item_attrs(new_item), _item_attrs(cand)
    visual = (
        0.50 * _color_score(na.get("color") or new_item.get("color"),
                            ca.get("color") or cand.get("color"))
        + 0.35 * _category_score(na.get("category") or new_item.get("category"),
                                 ca.get("category") or cand.get("category"))
        + 0.15 * _brand_score(na.get("brand") or new_item.get("brand"),
                              ca.get("brand") or cand.get("brand"))
    ) * 0.90  # conservative: no real image comparison happened

    field_parts = [
        _color_score(na.get("color") or new_item.get("color"),
                     ca.get("color") or cand.get("color")),
        _category_score(na.get("category") or new_item.get("category"),
                        ca.get("category") or cand.get("category")),
        _brand_score(na.get("brand") or new_item.get("brand"),
                     ca.get("brand") or cand.get("brand")),
    ]
    field_agree = sum(field_parts) / len(field_parts) / 100.0
    kw = jaccard(tokens(_item_text(new_item)), tokens(_item_text(cand)))
    description = 100 * (0.55 * field_agree + 0.45 * min(1.0, kw * 3.0))

    reasons = []
    cat_a = (na.get("category") or new_item.get("category") or "").lower()
    cat_b = (ca.get("category") or cand.get("category") or "").lower()
    if cat_a and cat_a == cat_b:
        reasons.append(f"same category ({cat_a})")
    col_a = _color_tokens(na.get("color") or new_item.get("color") or "")
    col_b = _color_tokens(ca.get("color") or cand.get("color") or "")
    if col_a and col_b and col_a[0] == col_b[0]:
        reasons.append(f"colour matches ({col_b[0]})")
    br_a = (na.get("brand") or new_item.get("brand") or "").lower()
    br_b = (ca.get("brand") or cand.get("brand") or "").lower()
    if br_a and br_a == br_b and "unknown" not in br_a:
        reasons.append(f"same brand ({br_b.title()})")
    shared = tokens(_item_text(new_item)) & tokens(_item_text(cand))
    if len(shared) >= 3:
        sample = ", ".join(sorted(shared)[:4])
        reasons.append(f"{len(shared)} shared details ({sample})")
    if not reasons:
        reasons.append("no strong attribute overlap")
    return _clamp(visual), _clamp(description), "; ".join(reasons).capitalize()


async def matching_agent(new_item: dict) -> list[dict]:
    """Score the new item against opposite-type open items and store the top matches."""
    opposite = "found" if new_item["type"] == "lost" else "lost"
    with get_db() as db:
        rows = db.execute(
            """SELECT * FROM items
               WHERE type = ? AND status IN ('open','matched','verifying')
                 AND id != ? ORDER BY datetime(created_at) DESC LIMIT 25""",
            (opposite, new_item["id"]),
        ).fetchall()
    candidates = [row_to_dict(r) for r in rows]

    log_activity(new_item["id"], None, "Matching Agent",
                 f"Scanning {len(candidates)} open {opposite} items",
                 "candidate pool loaded")
    if not candidates:
        log_activity(new_item["id"], None, "Matching Agent", "No candidates",
                     "Nothing of the opposite type is open right now", "warn")
        return []

    ai_scores = {}
    if ai_enabled():
        block = "\n".join(
            f"- id={c['id']} | title: {c['title']} | desc: {c['description'][:220]} | "
            f"attrs: {json.dumps(_item_attrs(c))[:220]} | where: {c.get('location_text','')}"
            for c in candidates
        )
        payload = await gemini_json(
            prompts.MATCHING_SYSTEM,
            prompts.MATCHING_USER.format(
                new_type=new_item["type"].upper(), new_title=new_item["title"],
                new_description=new_item.get("description", ""),
                new_attributes=json.dumps(_item_attrs(new_item)),
                new_location=new_item.get("location_text", ""),
                cand_type=opposite.upper(), candidates_block=block,
            ),
            image=new_item.get("image"),
            temperature=0.1,
        )
        if isinstance(payload, dict) and isinstance(payload.get("matches"), list):
            for m in payload["matches"]:
                try:
                    ai_scores[int(m.get("candidate_id"))] = m
                except (TypeError, ValueError):
                    continue
            log_activity(new_item["id"], None, "Matching Agent",
                         "Gemini visual + text comparison done",
                         f"{len(ai_scores)} candidates scored by the model", "success")
        else:
            log_activity(new_item["id"], None, "Matching Agent",
                         "AI comparison unavailable",
                         "Falling back to local similarity scoring", "warn")

    scored = []
    for cand in candidates:
        ai = ai_scores.get(cand["id"])
        if ai:
            visual = _clamp(ai.get("visual"))
            description = _clamp(ai.get("description"))
            reason = str(ai.get("reasoning") or "")[:300]
        else:
            visual, description, reason = _heuristic_pair(new_item, cand)

        if new_item["type"] == "lost":
            lost, found = new_item, cand
        else:
            lost, found = cand, new_item

        secret = secret_check(lost, found)
        if secret["confirmed"]:
            reason = (reason + "; both posts describe the same hidden detail").lstrip("; ")

        time_s, time_note = _time_score(lost["timestamp"], found["timestamp"])
        dist_km = haversine_km(lost.get("lat"), lost.get("lng"),
                               found.get("lat"), found.get("lng"))
        dist_s, dist_note = _distance_score(dist_km)

        confidence = (
            0.35 * visual + 0.30 * description + 0.15 * time_s + 0.20 * dist_s
        )
        scored.append({
            "candidate": cand, "lost_item_id": lost["id"], "found_item_id": found["id"],
            "confidence": round(confidence, 1), "reasoning": reason,
            "breakdown": {
                "visual": round(visual, 1), "description": round(description, 1),
                "time": round(time_s, 1), "distance": round(dist_s, 1),
                "time_note": time_note, "distance_note": dist_note,
                "secret_confirmed": secret["confirmed"],
                "distance_km": None if dist_km is None else round(dist_km, 2),
                "engine": "gemini" if ai else "local",
            },
        })

    scored.sort(key=lambda s: s["confidence"], reverse=True)
    log_activity(new_item["id"], None, "Matching Agent", "Candidates scored",
                 " | ".join(
                     f"#{s['candidate']['id']} {s['confidence']:.0f}%" for s in scored[:5]
                 ) or "no scores", "info")

    top = [s for s in scored if s["confidence"] >= MIN_MATCH_CONFIDENCE][:MAX_MATCHES]
    saved = []
    with get_db() as db:
        for s in top:
            existing = db.execute(
                """SELECT id FROM matches WHERE lost_item_id = ? AND found_item_id = ?""",
                (s["lost_item_id"], s["found_item_id"]),
            ).fetchone()
            if existing:
                db.execute(
                    """UPDATE matches SET confidence = ?, reasoning = ?, breakdown = ?
                       WHERE id = ?""",
                    (s["confidence"], s["reasoning"], json.dumps(s["breakdown"]),
                     existing["id"]),
                )
                match_id = existing["id"]
            else:
                cur = db.execute(
                    """INSERT INTO matches (lost_item_id, found_item_id, confidence, reasoning,
                           breakdown, status, created_at) VALUES (?,?,?,?,?,?,?)""",
                    (s["lost_item_id"], s["found_item_id"], s["confidence"], s["reasoning"],
                     json.dumps(s["breakdown"]), "open", now_iso()),
                )
                match_id = cur.lastrowid
            saved.append({**s, "match_id": match_id})

        if top:
            # Prune stale 'open' matches for this item that fell out of top results on rematch
            # and have no verification/chat history attached.
            kept_ids = [s["match_id"] for s in saved]
            placeholders = ",".join("?" for _ in kept_ids)
            db.execute(
                f"""DELETE FROM matches
                    WHERE (lost_item_id = ? OR found_item_id = ?)
                      AND status = 'open'
                      AND id NOT IN ({placeholders})
                      AND id NOT IN (SELECT match_id FROM verifications)
                      AND id NOT IN (SELECT match_id FROM messages)""",
                (new_item["id"], new_item["id"], *kept_ids),
            )
            matched_item_ids = [new_item["id"]] + [s["candidate"]["id"] for s in saved]
            id_placeholders = ",".join("?" for _ in matched_item_ids)
            db.execute(
                f"UPDATE items SET status = 'matched' WHERE id IN ({id_placeholders}) AND status = 'open'",
                matched_item_ids,
            )
        else:
            db.execute(
                """DELETE FROM matches
                   WHERE (lost_item_id = ? OR found_item_id = ?)
                     AND status = 'open'
                     AND id NOT IN (SELECT match_id FROM verifications)
                     AND id NOT IN (SELECT match_id FROM messages)""",
                (new_item["id"], new_item["id"]),
            )

    if top:
        log_activity(new_item["id"], saved[0]["match_id"] if saved else None,
                     "Matching Agent", "Top match selected",
                     f"{len(top)} match(es) above {MIN_MATCH_CONFIDENCE}% - best "
                     f"{top[0]['confidence']:.0f}% with item #{top[0]['candidate']['id']}",
                     "success")
    else:
        log_activity(new_item["id"], None, "Matching Agent", "No strong match",
                     f"Nothing above {MIN_MATCH_CONFIDENCE}% confidence yet - "
                     "we will keep watching", "warn")

    for s in saved:
        log_activity(
            new_item["id"], s["match_id"], "Matching Agent",
            f"Match created: {s['confidence']:.0f}% with item #{s['candidate']['id']}",
            s["reasoning"] or "similar attributes", "success",
        )
    return saved


# ---------------------------------------------------------------------------
# Agent 3 - Verification Agent
# ---------------------------------------------------------------------------
QUESTION_TEMPLATES = {
    "bag": [
        ("What is inside the bag right now?", "contents are never in the listing"),
        ("Is anything stuck on the outside of the bag?", "stickers and marks are hidden detail"),
        ("What name or text is written on the inside tag?", "inner tags prove ownership"),
    ],
    "phone": [
        ("What does the lock screen wallpaper show?", "wallpaper is private to the owner"),
        ("Is anything kept inside the phone case?", "case contents are hidden"),
        ("Describe any crack, scratch or mark on the phone.", "damage is a strong identifier"),
    ],
    "wallet": [
        ("What is inside the wallet apart from money?", "contents prove ownership"),
        ("What colour is the inner lining?", "inner colour is not visible"),
        ("Is any name or number written or stamped inside?", "markings are hidden detail"),
    ],
    "keys": [
        ("How many keys are on the ring?", "count is a hidden detail"),
        ("Is any keychain or charm attached? Describe it.", "charms are distinctive"),
        ("What colour is the head or cap of the main key?", "colour detail is hidden"),
    ],
    "bottle": [
        ("Is any name or mark written on the bottle?", "markings are hidden detail"),
        ("Is there any dent or scratch on the bottle?", "damage identifies the owner"),
        ("Is anything attached to the bottle, like a band or strap?", "attachments are hidden"),
    ],
    "electronics": [
        ("What is the device's name or pairing name?", "device names are private"),
        ("Is there any scratch, sticker or engraving on it?", "marks are hidden detail"),
        ("What was it kept in or attached to?", "accessories are hidden"),
    ],
    "other": [
        ("Describe a mark, damage or repair that is not visible in the photo.", "hidden marks"),
        ("What was inside or attached to the item?", "contents are hidden"),
        ("Is any name, sticker or tag on it?", "tags are hidden detail"),
    ],
}


def _heuristic_questions(category: str) -> list[dict]:
    cat = (category or "other").lower()
    if cat not in QUESTION_TEMPLATES:
        cat = "other"
    return [{"question": q, "why": w} for q, w in QUESTION_TEMPLATES[cat]]


async def generate_questions(match: dict, lost_item: dict, found_item: dict) -> list[dict]:
    log_activity(lost_item["id"], match["id"], "Verification Agent",
                 "Generating ownership questions",
                 "hidden-detail questions, item details stay private")

    questions = None
    if ai_enabled():
        payload = await gemini_json(
            prompts.QUESTIONS_SYSTEM,
            prompts.QUESTIONS_USER.format(
                category=_item_attrs(found_item).get("category") or found_item.get("category"),
                title=found_item["title"], description=found_item.get("description", ""),
                attributes=json.dumps(_item_attrs(found_item)),
            ),
            temperature=0.4,
        )
        if isinstance(payload, dict) and isinstance(payload.get("questions"), list):
            cleaned = []
            for q in payload["questions"][:3]:
                if isinstance(q, dict) and q.get("question"):
                    cleaned.append({"question": str(q["question"])[:180],
                                    "why": str(q.get("why", ""))[:120]})
                elif isinstance(q, str) and q.strip():
                    cleaned.append({"question": q.strip()[:180], "why": ""})
            if len(cleaned) == 3:
                questions = cleaned

    used_ai = questions is not None
    if not used_ai:
        questions = _heuristic_questions(
            _item_attrs(found_item).get("category") or found_item.get("category")
        )
        log_activity(lost_item["id"], match["id"], "Verification Agent",
                     "Question bank used", "Gemini unavailable - using local question bank",
                     "warn")

    with get_db() as db:
        cur = db.execute(
            """INSERT INTO verifications (match_id, questions, answers, verdict, score,
                   reasoning, created_at) VALUES (?,?,?,?,?,?,?)""",
            (match["id"], json.dumps(questions), "[]", "", 0, "", now_iso()),
        )
        verification_id = cur.lastrowid
        db.execute("UPDATE matches SET status = 'verifying' WHERE id = ?", (match["id"],))
        db.execute("UPDATE items SET status = 'verifying' WHERE id IN (?,?)",
                   (lost_item["id"], found_item["id"]))

    log_activity(lost_item["id"], match["id"], "Verification Agent",
                 "3 questions ready for the claimant",
                 " / ".join(q["question"][:50] for q in questions), "success")
    return {"verification_id": verification_id, "questions": questions,
            "engine": "gemini" if used_ai else "local"}


def _heuristic_verdict(answers: list[str], private_notes: str) -> dict:
    notes_tokens = tokens(private_notes)
    if not notes_tokens:
        # Nothing to compare against: never punish the claimant for that.
        return {
            "verdict": "uncertain", "score": 50,
            "reasoning": ("The finder did not leave any private details, so the answers "
                          "could not be checked. Meet in a public place and confirm the "
                          "item together before handing it over."),
            "per_question": [{"question": "", "matched": False,
                              "note": "no private details on record"} for _ in answers],
        }
    per_question, scores = [], []
    for ans in answers:
        a_tokens = tokens(ans)
        if not a_tokens or not notes_tokens:
            per_question.append({"question": "", "matched": False, "note": "no detail"})
            scores.append(0.0)
            continue
        # Divide by at least 3 so a single lucky word cannot pass as real knowledge.
        overlap = len(a_tokens & notes_tokens) / max(3, len(a_tokens))
        scores.append(overlap)
        per_question.append({
            "question": "", "matched": overlap >= 0.25,
            "note": (f"{len(a_tokens & notes_tokens)} of this answer's details match the "
                     f"finder's private notes"),
        })
    avg = sum(scores) / len(scores) if scores else 0.0
    strong = sum(1 for s in scores if s >= 0.3)
    score = round(min(100, avg * 115))
    if avg >= 0.42 and strong >= 2:
        verdict = "verified"
    elif avg >= 0.28:
        verdict = "uncertain"
    else:
        verdict = "rejected"
    reasoning = (
        f"{strong} of {len(scores)} answers matched concrete details from the finder's "
        f"private notes (average detail overlap {round(avg * 100)}%)."
    )
    return {"verdict": verdict, "score": score, "reasoning": reasoning,
            "per_question": per_question}


async def judge_verification(match: dict, lost_item: dict, found_item: dict,
                             questions: list[dict], answers: list[str]) -> dict:
    log_activity(lost_item["id"], match["id"], "Verification Agent",
                 "Comparing answers with the finder's private notes",
                 f"{len(answers)} answers received")

    private_notes = (found_item.get("private_notes") or "").strip()
    result = None
    if ai_enabled():
        answers_block = "\n".join(
            f"Q{i + 1}: {q.get('question', '')}\nA{i + 1}: {a}" for i, (q, a) in
            enumerate(zip(questions, answers))
        )
        payload = await gemini_json(
            prompts.VERDICT_SYSTEM,
            prompts.VERDICT_USER.format(
                category=_item_attrs(found_item).get("category") or found_item.get("category"),
                title=lost_item["title"], description=lost_item.get("description", ""),
                private_notes=private_notes or "(the finder left no private notes)",
                answers_block=answers_block,
            ),
            temperature=0.1,
        )
        if isinstance(payload, dict) and payload.get("verdict") in (
                "verified", "uncertain", "rejected"):
            result = {
                "verdict": payload["verdict"],
                "score": _clamp(payload.get("score", 50)),
                "reasoning": str(payload.get("reasoning", ""))[:500],
                "per_question": payload.get("per_question") or [],
                "engine": "gemini",
            }

    if result is None:
        result = _heuristic_verdict(answers, private_notes)
        result["engine"] = "local"
        log_activity(lost_item["id"], match["id"], "Verification Agent",
                     "Local verdict engine used",
                     "Gemini unavailable - scored by detail overlap", "warn")

    # The owner had to declare a secret when posting; check it against the finder's notes.
    result["secret_check"] = secret_check(lost_item, found_item)
    if result["secret_check"]["confirmed"]:
        log_activity(lost_item["id"], match["id"], "Verification Agent",
                     "Owner's secret confirmed by the finder",
                     f"{result['secret_check']['shared_details']} hidden detail(s) described "
                     "independently by both sides", "success")

    with get_db() as db:
        db.execute(
            """UPDATE verifications SET answers = ?, verdict = ?, score = ?, reasoning = ?
               WHERE id = (SELECT id FROM verifications WHERE match_id = ?
                           ORDER BY id DESC LIMIT 1)""",
            (json.dumps(answers), result["verdict"], result["score"],
             result["reasoning"], match["id"]),
        )
        db.execute("UPDATE matches SET status = ? WHERE id = ?",
                   (result["verdict"], match["id"]))
        if result["verdict"] == "verified":
            db.execute("UPDATE items SET status = 'verified' WHERE id IN (?,?)",
                       (lost_item["id"], found_item["id"]))
        elif result["verdict"] == "rejected":
            db.execute("UPDATE items SET status = 'open' WHERE id IN (?,?)",
                       (lost_item["id"], found_item["id"]))

    log_activity(
        lost_item["id"], match["id"], "Verification Agent",
        f"Verdict: {result['verdict'].upper()} (score {result['score']:.0f})",
        result["reasoning"],
        "success" if result["verdict"] == "verified" else "warn",
    )
    return result


# ---------------------------------------------------------------------------
# Agent 3b - Verification Agent in the chat
# ---------------------------------------------------------------------------
def _chat_bank(found_item: dict) -> list[dict]:
    return _heuristic_questions(
        _item_attrs(found_item).get("category") or found_item.get("category")
    )


def _next_question(bank: list[dict], history: list[dict]) -> str:
    asked = sum(1 for m in history if m.get("sender") == "agent" and "?" in (m.get("body") or ""))
    if not bank:
        return "Can you describe a detail about it that is not in the photo?"
    return bank[asked % len(bank)]["question"]


async def chat_reply(match: dict, lost_item: dict, found_item: dict, owner_text: str,
                     history: list[dict]) -> dict:
    """Answer the owner inside the chat, without ever leaking the finder's notes."""
    notes = (found_item.get("private_notes") or "").strip()
    note_tokens = tokens(notes)
    hits = sorted(tokens(owner_text) & note_tokens)
    bank = _chat_bank(found_item)
    engine = "local"
    reply = None
    ai_matched = None
    ai_matched_count = None
    ai_done = None

    if ai_enabled() and notes:
        convo = "\n".join(
            f"{m.get('sender')}: {(m.get('body') or '')[:200]}" for m in history[-8:]
        ) or "(no messages yet)"
        payload = await gemini_json(
            prompts.CHAT_SYSTEM,
            prompts.CHAT_USER.format(
                title=lost_item.get("title", ""),
                category=_item_attrs(found_item).get("category") or found_item.get("category"),
                private_notes=notes,
                history=convo,
                message=owner_text,
            ),
            temperature=0.4,
        )
        if isinstance(payload, dict) and payload.get("reply"):
            reply = str(payload["reply"])[:400]
            engine = "gemini"
            if isinstance(payload.get("matched"), bool):
                ai_matched = payload["matched"]
            if isinstance(payload.get("matched_count"), (int, float)):
                ai_matched_count = int(payload["matched_count"])
            if isinstance(payload.get("done"), bool):
                ai_done = payload["done"]

    if reply is None:
        if len(hits) >= 2:
            reply = ("That matches what the finder described — I've noted it. "
                     "Anything else that is not visible in the photo?")
        elif len(hits) == 1:
            reply = ("Partially noted. Can you add one more detail? " +
                     _next_question(bank, history))
        else:
            reply = ("Thanks. To check this is really yours: " +
                     _next_question(bank, history))

    owner_texts = [m.get("body") or "" for m in history if m.get("sender") == "owner"]
    owner_texts.append(owner_text)
    distinct = set()
    for t in owner_texts:
        distinct |= (tokens(t) & note_tokens)
    done = ai_done if ai_done is not None else (len(distinct) >= 5)
    matched = ai_matched if ai_matched is not None else bool(hits)
    matched_count = ai_matched_count if ai_matched_count is not None else len(hits)

    log_activity(
        lost_item["id"], match["id"], "Verification Agent",
        "Read the owner's chat message",
        (f"{matched_count} detail(s) matched the finder's private notes"
         if matched else "no private detail matched yet"),
        "success" if matched else "info",
    )
    return {"reply": reply, "matched": matched, "matched_count": matched_count,
            "distinct_details": len(distinct), "done": done, "engine": engine}


def chat_evidence(found_item: dict, owner_texts: list[str]) -> dict:
    """Score ownership from everything the owner has said in the chat."""
    note_tokens = tokens(found_item.get("private_notes") or "")
    found = set()
    for t in owner_texts:
        found |= (tokens(t) & note_tokens)
    hits = len(found)
    if not note_tokens:
        return {"verdict": "uncertain", "score": 50,
                "reasoning": ("The finder left no private details, so the chat cannot be "
                              "checked automatically. Meet in a public place and confirm "
                              "the item together."),
                "matched_details": [], "engine": "local"}
    if hits >= 5:
        verdict, score = "verified", min(100, 45 + hits * 6)
        reasoning = (f"The owner described {hits} details in chat that match the finder's "
                     "private notes, which were never shown publicly.")
    elif hits >= 2:
        verdict, score = "uncertain", 40 + hits * 6
        reasoning = (f"Only {hits} details in the chat match the finder's private notes. "
                     "Ask for one or two more hidden details before handing over.")
    else:
        verdict, score = "rejected", max(5, hits * 10)
        reasoning = ("Nothing the owner said in chat matches the finder's private notes.")
    return {"verdict": verdict, "score": score, "reasoning": reasoning,
            "matched_details": sorted(found), "engine": "local"}


async def verify_from_chat(match: dict, lost_item: dict, found_item: dict,
                           owner_texts: list[str]) -> dict:
    notes = (found_item.get("private_notes") or "").strip()
    result = None
    if ai_enabled() and notes:
        payload = await gemini_json(
            prompts.CHAT_VERDICT_SYSTEM,
            prompts.CHAT_VERDICT_USER.format(
                title=lost_item.get("title", ""),
                category=_item_attrs(found_item).get("category") or found_item.get("category"),
                private_notes=notes,
                owner_messages="\n".join(f"- {t}" for t in owner_texts),
            ),
            temperature=0.1,
        )
        if isinstance(payload, dict) and payload.get("verdict") in (
                "verified", "uncertain", "rejected"):
            result = {
                "verdict": payload["verdict"],
                "score": _clamp(payload.get("score", 50)),
                "reasoning": str(payload.get("reasoning", ""))[:500],
                "matched_details": [],
                "engine": "gemini",
            }
    if result is None:
        result = chat_evidence(found_item, owner_texts)
    result["secret_check"] = secret_check(lost_item, found_item)
    log_activity(lost_item["id"], match["id"], "Verification Agent",
                 f"Verdict from chat: {result['verdict'].upper()} (score {result['score']:.0f})",
                 result["reasoning"],
                 "success" if result["verdict"] == "verified" else "warn")
    with get_db() as db:
        db.execute(
            """INSERT INTO verifications (match_id, questions, answers, verdict, score,
                   reasoning, created_at) VALUES (?,?,?,?,?,?,?)""",
            (match["id"], json.dumps([]), json.dumps(owner_texts), result["verdict"],
             result["score"], result["reasoning"], now_iso()),
        )
        db.execute("UPDATE matches SET status = ? WHERE id = ?",
                   (result["verdict"], match["id"]))
        if result["verdict"] == "verified":
            db.execute("UPDATE items SET status = 'verified' WHERE id IN (?,?)",
                       (lost_item["id"], found_item["id"]))
        elif result["verdict"] == "rejected":
            db.execute("UPDATE items SET status = 'open' WHERE id IN (?,?)",
                       (lost_item["id"], found_item["id"]))
    return result


# ---------------------------------------------------------------------------
# Agent 4 - Notification and Recovery Agent
# ---------------------------------------------------------------------------
async def recovery_agent(match: dict, lost_item: dict, found_item: dict,
                         score: float) -> dict:
    log_activity(lost_item["id"], match["id"], "Notification Agent",
                 "Ownership verified - drafting messages and pickup plan",
                 f"score {score:.0f}/100")

    plan = None
    if ai_enabled():
        payload = await gemini_json(
            prompts.RECOVERY_SYSTEM,
            prompts.RECOVERY_USER.format(
                title=lost_item["title"],
                category=_item_attrs(found_item).get("category") or found_item.get("category"),
                found_location=found_item.get("location_text", ""),
                owner_name=lost_item.get("contact_name", ""),
                owner_email=lost_item.get("contact_email", ""),
                finder_name=found_item.get("contact_name", ""),
                finder_email=found_item.get("contact_email", ""),
                score=f"{score:.0f}",
            ),
            temperature=0.5,
        )
        if isinstance(payload, dict) and payload.get("owner_message"):
            plan = {k: str(payload.get(k, "")) for k in
                    ("finder_message", "owner_message", "pickup_spot", "pickup_time",
                     "safety_tip")}
            plan["engine"] = "gemini"

    if plan is None:
        spot = (found_item.get("location_text") or "the local police station").split(",")[0]
        plan = {
            "finder_message": (
                f"Hi {found_item.get('contact_name', 'there')}! The owner of the "
                f"{lost_item['title'].lower()} has been verified. Please bring it to "
                f"{spot} - main help desk - tomorrow between 5 and 6 PM. Thank you for "
                "doing the right thing!"
            ),
            "owner_message": (
                f"Good news {lost_item.get('contact_name', 'there')}! Your "
                f"{lost_item['title'].lower()} has been verified as yours. Meet the finder "
                f"at {spot} - main help desk - tomorrow between 5 and 6 PM. Carry a photo "
                "ID and your purchase proof if you have it."
            ),
            "pickup_spot": f"{spot} - main help desk (public, staffed, well lit)",
            "pickup_time": "Tomorrow, 5:00 - 6:00 PM",
            "safety_tip": "Meet in the public lobby, never at a private address, and "
                          "unlock the item in front of the staff.",
            "engine": "local",
        }

    with get_db() as db:
        db.execute(
            """INSERT INTO notifications (match_id, item_id, recipient, channel, message,
                   created_at) VALUES (?,?,?,?,?,?)""",
            (match["id"], found_item["id"], found_item.get("contact_email", ""),
             "in-app (simulated)", plan["finder_message"], now_iso()),
        )
        db.execute(
            """INSERT INTO notifications (match_id, item_id, recipient, channel, message,
                   created_at) VALUES (?,?,?,?,?,?)""",
            (match["id"], lost_item["id"], lost_item.get("contact_email", ""),
             "in-app (simulated)", plan["owner_message"], now_iso()),
        )
        db.execute("UPDATE matches SET status = 'verified', plan = ? WHERE id = ?",
                   (json.dumps(plan), match["id"]))
        db.execute("UPDATE items SET status = 'verified' WHERE id IN (?,?)",
                   (lost_item["id"], found_item["id"]))

    log_activity(lost_item["id"], match["id"], "Notification Agent",
                 "Messages sent to both users",
                 f"finder: {found_item.get('contact_email', '')} | owner: "
                 f"{lost_item.get('contact_email', '')} (simulated in-app)",
                 "success")
    log_activity(lost_item["id"], match["id"], "Recovery Agent",
                 f"Pickup plan: {plan['pickup_spot']}",
                 f"{plan['pickup_time']} - {plan['safety_tip'][:90]}", "success")
    print(f"[notification] -> {found_item.get('contact_email')}: {plan['finder_message']}")
    print(f"[notification] -> {lost_item.get('contact_email')}: {plan['owner_message']}")

    return plan


def mark_returned(match: dict, lost_item: dict, found_item: dict) -> None:
    with get_db() as db:
        db.execute("UPDATE matches SET status = 'returned' WHERE id = ?", (match["id"],))
        db.execute("UPDATE items SET status = 'returned' WHERE id IN (?,?)",
                   (lost_item["id"], found_item["id"]))
    log_activity(lost_item["id"], match["id"], "Recovery Agent",
                 "Item marked as RETURNED",
                 f"'{lost_item['title']}' handed back to {lost_item.get('contact_name', 'owner')}",
                 "success")


# ---------------------------------------------------------------------------
# Agent 5 - Location Agent
# ---------------------------------------------------------------------------
INDIA_PLACES = [
    # Bengaluru
    ("Indiranagar Metro Station, Bengaluru", 12.9784, 77.6408,
     {"indiranagar", "100ft", "cmh", "bengaluru", "bangalore"}),
    ("Cubbon Park, Kasturba Road, Bengaluru", 12.9763, 77.5929,
     {"cubbon", "kasturba", "vidhana", "soudha"}),
    ("MG Road Metro Station, Bengaluru", 12.9756, 77.6066,
     {"mg", "mahatma", "gandhi", "trinity"}),
    ("Church Street, Shanthala Nagar, Bengaluru", 12.9750, 77.6042,
     {"church", "blossoms"}),
    ("Koramangala 4th Block, Bengaluru", 12.9352, 77.6245,
     {"koramangala", "sony", "third", "wave", "forum"}),
    ("HSR Layout, 27th Main, Bengaluru", 12.9121, 77.6446,
     {"hsr", "27th", "agara"}),
    ("Silk Board Junction, Bengaluru", 12.9177, 77.6238,
     {"silk", "board", "bmtc"}),
    ("IISc Central Library, Malleswaram, Bengaluru", 13.0219, 77.5671,
     {"iisc", "malleswaram", "malleshwaram"}),
    ("Whitefield / ITPL Main Road, Bengaluru", 12.9850, 77.7366,
     {"whitefield", "itpl", "phoenix", "marketcity"}),
    ("Electronic City Phase 1, Bengaluru", 12.8452, 77.6602,
     {"electronic", "infosys", "wipro"}),
    ("Kempegowda International Airport, Bengaluru", 13.1986, 77.7066,
     {"kial", "devanahalli"}),
    # Delhi NCR
    ("Connaught Place, New Delhi", 28.6315, 77.2167,
     {"connaught", "cp", "rajiv", "chowk", "delhi", "new"}),
    ("Hauz Khas Village, New Delhi", 28.5534, 77.1944,
     {"hauz", "khas", "iit"}),
    ("Chandni Chowk, Old Delhi", 28.6506, 77.2303,
     {"chandni", "chowk", "red", "fort"}),
    ("Cyber Hub, DLF Phase 2, Gurugram", 28.4950, 77.0895,
     {"gurugram", "gurgaon", "cyber", "hub", "dlf"}),
    ("Sector 18 Market, Noida", 28.5708, 77.3261,
     {"noida", "sector", "18", "atta"}),
    # Mumbai
    ("Andheri Metro Station, Mumbai", 19.1197, 72.8468,
     {"andheri", "versova", "mumbai"}),
    ("Marine Drive, Mumbai", 18.9432, 72.8235,
     {"marine", "nariman", "churchgate", "promenade"}),
    ("Bandra Linking Road, Mumbai", 19.0650, 72.8360,
     {"bandra", "linking", "hill", "bandstand"}),
    ("Dadar Station, Mumbai", 19.0178, 72.8478,
     {"dadar", "shivaji", "siddhivinayak"}),
    ("Chhatrapati Shivaji Maharaj Terminus, Mumbai", 18.9398, 72.8355,
     {"csmt", "cst", "vt", "fort", "colaba"}),
    # Hyderabad
    ("Hitech City / Cyber Towers, Hyderabad", 17.4435, 78.3772,
     {"hitech", "hitec", "madhapur", "cyber", "hyderabad"}),
    ("Charminar / Laad Bazaar, Hyderabad", 17.3616, 78.4747,
     {"charminar", "laad", "old", "city"}),
    ("Banjara Hills, Hyderabad", 17.4156, 78.4347,
     {"banjara", "jubilee", "gvk"}),
    # Chennai
    ("T. Nagar Bus Terminus, Chennai", 13.0418, 80.2341,
     {"nagar", "pondicherry", "pondibazaar", "chennai"}),
    ("Marina Beach, Chennai", 13.0500, 80.2824,
     {"marina", "beach", "mylapore"}),
    ("Anna Nagar Tower Park, Chennai", 13.0850, 80.2101,
     {"anna", "tower", "guindy"}),
    # Pune
    ("FC Road, Shivajinagar, Pune", 18.5236, 73.8415,
     {"fc", "fergusson", "shivajinagar", "pune"}),
    ("Koregaon Park, Pune", 18.5362, 73.8940,
     {"koregaon", "kp", "viman", "kalyani"}),
    ("Hinjewadi Phase 1, Pune", 18.5913, 73.7389,
     {"hinjewadi", "wakad", "baner"}),
    # Kolkata
    ("Park Street Metro Station, Kolkata", 22.5535, 88.3526,
     {"park", "esplanade", "kolkata", "calcutta"}),
    ("Salt Lake Sector V, Kolkata", 22.5735, 88.4331,
     {"salt", "lake", "sector", "newtown"}),
    # Other major Indian cities
    ("MI Road, Jaipur", 26.9154, 75.8055,
     {"jaipur", "mi", "panch", "batti", "johari", "pink"}),
    ("Sabarmati Riverfront / CG Road, Ahmedabad", 23.0300, 72.5700,
     {"ahmedabad", "sabarmati", "cg", "sg", "highway"}),
    ("MG Road, Ernakulam, Kochi", 9.9735, 76.2830,
     {"kochi", "cochin", "ernakulam", "fort", "lulu"}),
    ("Sector 17 Plaza, Chandigarh", 30.7398, 76.7830,
     {"chandigarh", "17", "sukhna", "elante"}),
    ("Hazratganj, Lucknow", 26.8500, 80.9499,
     {"lucknow", "hazratganj", "gomti"}),
    ("Panjim Church Square, Goa", 15.4989, 73.8278,
     {"goa", "panjim", "panaji", "calangute", "baga"}),
]


def _heuristic_locate(query: str, lat: float | None, lng: float | None) -> dict:
    q_words = set(re.findall(r"[a-z0-9]+", (query or "").lower()))
    best = None
    best_score = 0
    for name, plat, plng, kws in INDIA_PLACES:
        head = name.split(",", 1)[0].lower()
        overlap = len(q_words & kws) * 2
        for w in q_words:
            if len(w) <= 2:
                continue
            if _contains_word(head, w):
                overlap += 3
            elif _contains_word(name.lower(), w):
                overlap += 1
        if overlap > best_score:
            best_score = overlap
            best = (name, plat, plng)

    cleaned = (query or "").strip()
    if best and best_score >= 1:
        name, plat, plng = best
        conf = "high" if best_score >= 2 else "medium"
        return {
            "place_name": name,
            "search_query": f"{cleaned}, India" if "india" not in cleaned.lower() else cleaned,
            "lat": plat,
            "lng": plng,
            "confidence": conf,
            "note": f"Matched Indian landmark '{name}' from your description.",
        }

    search_q = cleaned
    if "india" not in cleaned.lower():
        search_q = f"{cleaned}, India"
    return {
        "place_name": cleaned,
        "search_query": search_q,
        "lat": lat if lat is not None else 20.5937,
        "lng": lng if lng is not None else 78.9629,
        "confidence": "approximate",
        "note": "Refined your clue for map search across India.",
    }


async def location_agent(query: str, lat: float | None = None,
                         lng: float | None = None) -> dict:
    """Resolve a casual place description into a pin & geocoding query."""
    cleaned = (query or "").strip()
    log_activity(None, None, "Location Agent", "Resolving place clue", cleaned[:80])

    result = None
    engine = "local"
    if ai_enabled():
        payload = await gemini_json(
            prompts.LOCATION_SYSTEM,
            prompts.LOCATION_USER.format(
                query=cleaned,
                lat=f"{lat:.5f}" if lat is not None else "unknown",
                lng=f"{lng:.5f}" if lng is not None else "unknown",
            ),
            temperature=0.1,
        )
        if isinstance(payload, dict) and payload.get("place_name"):
            try:
                plat = float(payload["lat"])
                plng = float(payload["lng"])
            except (TypeError, ValueError, KeyError):
                plat, plng = None, None
            if plat is not None and plng is not None and -90 <= plat <= 90 and -180 <= plng <= 180:
                result = {
                    "place_name": str(payload["place_name"])[:140],
                    "search_query": str(payload.get("search_query") or payload["place_name"])[:160],
                    "lat": round(plat, 5),
                    "lng": round(plng, 5),
                    "confidence": str(payload.get("confidence") or "medium"),
                    "note": str(payload.get("note") or "")[:200],
                }
                engine = "gemini"

    if result is None:
        result = _heuristic_locate(cleaned, lat, lng)

    result["engine"] = engine
    log_activity(
        None, None, "Location Agent",
        f"Pinned: {result['place_name']}",
        f"{result['lat']:.5f}, {result['lng']:.5f} ({result['confidence']}, {engine})",
        "success" if result["confidence"] != "approximate" else "info",
    )
    return result


# ---------------------------------------------------------------------------
# Agent 6 - Smart Detective Assistant
# ---------------------------------------------------------------------------
def _search_public_items(query: str, limit: int = 4) -> tuple[list[dict], dict]:
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM items ORDER BY datetime(created_at) DESC, id DESC LIMIT 60"
        ).fetchall()
    all_items = [row_to_dict(r) for r in rows]
    stats = {
        "total": len(all_items),
        "lost": sum(1 for i in all_items if i.get("type") == "lost"),
        "found": sum(1 for i in all_items if i.get("type") == "found"),
        "open": sum(1 for i in all_items if i.get("status") != "returned"),
        "returned": sum(1 for i in all_items if i.get("status") == "returned"),
    }
    q_low = (query or "").lower()
    q_tokens = tokens(query)
    want_type = None
    if "found" in q_low and "lost" not in q_low:
        want_type = "found"
    elif "lost" in q_low and "found" not in q_low:
        want_type = "lost"

    scored = []
    for it in all_items:
        hay = " ".join([
            it.get("title", ""), it.get("description", ""), it.get("category", ""),
            it.get("color", ""), it.get("brand", ""), it.get("location_text", ""),
        ])
        h_tokens = tokens(hay)
        overlap = len(q_tokens & h_tokens)
        if want_type and it.get("type") == want_type and overlap > 0:
            overlap += 1
        if overlap > 0:
            scored.append((overlap, it))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [it for _, it in scored[:limit]], stats


def _safe_item_card(it: dict) -> dict:
    return {
        "id": it["id"],
        "type": it["type"],
        "title": it["title"],
        "location_text": it.get("location_text", ""),
        "status": it.get("status", "open"),
    }


def _heuristic_assistant(message: str, matches: list[dict], stats: dict) -> dict:
    q = (message or "").lower().strip()
    actions = []
    item_cards = [_safe_item_card(it) for it in matches[:3]]

    if any(_contains_word(q, w) for w in ("how", "verify", "verification", "work", "works", "agent", "agents", "help")):
        reply = (
            "Here is how FindFuse works: 1) Post a lost or found item (Intake + Location "
            "Agents extract attributes and pin the spot anywhere in India). 2) The Matching Agent scores "
            "opposite-type posts by photo, text, time, and distance. 3) The Verification Agent "
            "asks 3 private questions or checks chat details before arranging a safe public pickup."
        )
        actions = ["run_demo", "report_lost", "timeline"]
    elif any(_contains_word(q, w) for w in ("stat", "stats", "count", "counts", "summary", "overview")) or "how many" in q:
        reply = (
            f"Right now FindFuse has {stats['total']} listed items across India ({stats['lost']} lost, "
            f"{stats['found']} found), with {stats['open']} active cases and "
            f"{stats['returned']} returned."
        )
        actions = ["report_lost", "report_found", "timeline"]
    elif any(_contains_word(q, w) for w in ("demo", "example", "test")):
        reply = (
            "You can click Run demo to post a lost black Adidas backpack near Indiranagar Metro, "
            "watch the agents match it at ~96%, autofill the hidden verification answers, and "
            "complete a safe handover."
        )
        actions = ["run_demo", "timeline"]
    elif item_cards:
        reply = (
            f"I found {len(item_cards)} relevant item(s) across India. "
            "Click any card below to inspect details, view matches, or start verification."
        )
        if _contains_word(q, "lost"):
            actions = ["report_lost"]
        elif _contains_word(q, "found"):
            actions = ["report_found"]
    elif any(_contains_word(q, w) for w in ("lost", "missing", "dropped", "forgot")):
        reply = (
            "I couldn't find an exact match in the live feed yet. Post your lost item with an "
            "India location pin and one private detail only you know — our agents will keep scanning "
            "every new found report automatically."
        )
        actions = ["report_lost"]
    elif any(_contains_word(q, w) for w in ("found", "picked", "handed")):
        reply = (
            "Thanks for helping! Post the found item with a photo, location pin, and "
            "private notes (stickers, contents, or tags) so the Verification Agent can confirm "
            "the true owner."
        )
        actions = ["report_found"]
    else:
        reply = (
            f"I'm FindFuse AI! Ask me to search {stats['total']} items across India (e.g. 'blue iPhone Delhi', "
            "'Marine Drive bottle', 'Koramangala' or 'FC Road keys'), check stats, or guide you through "
            "reporting or verifying an item."
        )
        actions = ["report_lost", "report_found", "run_demo"]

    return {"reply": reply, "items": item_cards, "actions": actions, "engine": "local"}


async def assistant_agent(message: str, history: list[dict] | None = None,
                          route: str = "#/home") -> dict:
    """Smart assistant that searches live items and guides the user."""
    cleaned = (message or "").strip()
    matches, stats = _search_public_items(cleaned, limit=5)

    if ai_enabled():
        with get_db() as db:
            recent_rows = db.execute(
                "SELECT id, type, title, category, color, brand, location_text, status "
                "FROM items ORDER BY id DESC LIMIT 20"
            ).fetchall()
        catalog = [dict(r) for r in recent_rows]
        by_id = {c["id"]: c for c in catalog}
        items_block = "\n".join(
            f"- id={c['id']} [{c['type'].upper()}] {c['title']} | {c['location_text']} | status={c['status']}"
            for c in catalog
        )
        hist_text = "\n".join(
            f"{m.get('role', 'user')}: {str(m.get('text', ''))[:160]}"
            for m in (history or [])[-6:]
        ) or "(none)"
        payload = await gemini_json(
            prompts.ASSISTANT_SYSTEM,
            prompts.ASSISTANT_USER.format(
                route=route or "#/home",
                stats=json.dumps(stats),
                items_block=items_block or "(empty)",
                history=hist_text,
                message=cleaned,
            ),
            temperature=0.3,
        )
        if isinstance(payload, dict) and payload.get("reply"):
            picked = []
            for raw_id in (payload.get("item_ids") or [])[:3]:
                try:
                    it = by_id.get(int(raw_id))
                    if it:
                        picked.append(_safe_item_card(it))
                except (TypeError, ValueError):
                    continue
            allowed = {"report_lost", "report_found", "run_demo", "timeline"}
            actions = [a for a in (payload.get("actions") or []) if a in allowed][:3]
            return {
                "reply": str(payload["reply"])[:600],
                "items": picked,
                "actions": actions,
                "engine": "gemini",
            }

    return _heuristic_assistant(cleaned, matches, stats)
