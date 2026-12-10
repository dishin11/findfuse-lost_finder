"""
Thin Gemini client: one function, strict-JSON parsing, never raises.

If GEMINI_API_KEY is missing or the API call fails, callers get None and switch to
the local heuristic engine in agents.py, so the demo always works end to end.
"""
from __future__ import annotations

import base64
import json
import logging
import re

import httpx

from .config import (
    AI_TIMEOUT_SECONDS,
    GEMINI_API_KEY,
    GEMINI_BASE_URL,
    GEMINI_MODEL,
    ai_enabled,
)

log = logging.getLogger("findit.ai")

# Last error, surfaced in the UI so a bad key/model is obvious instead of silent.
LAST_ERROR = {"message": "", "at": ""}


def _record_error(msg: str) -> None:
    from .db import now_iso

    LAST_ERROR["message"] = msg
    LAST_ERROR["at"] = now_iso()
    log.warning("AI call failed: %s", msg)


def parse_json_loose(text: str):
    """Parse JSON out of a model reply, tolerating fences and stray prose."""
    if not text:
        return None
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?", "", cleaned).strip()
    cleaned = re.sub(r"```$", "", cleaned).strip()
    try:
        return json.loads(cleaned)
    except ValueError:
        pass
    # Fall back to the outermost {...} or [...] block.
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = cleaned.find(opener), cleaned.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(cleaned[start:end + 1])
            except ValueError:
                continue
    return None


_SUPPORTED_IMAGE_MIMES = {
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/heic",
    "image/heif",
}


def _split_data_url(image: str):
    """'data:image/png;base64,AAA' -> ('image/png', 'AAA'); else (None, None)."""
    if not image or not image.startswith("data:") or ";base64," not in image:
        return None, None
    header, data = image.split(";base64,", 1)
    mime = (header[5:] or "image/jpeg").split(";", 1)[0].strip().lower()
    if mime not in _SUPPORTED_IMAGE_MIMES:
        return None, None
    try:
        base64.b64decode(data[:64] + "==", validate=False)
    except Exception:  # noqa: BLE001 - any decode issue means "no usable image"
        return None, None
    return mime, data


async def gemini_json(
    system_prompt: str,
    user_text: str,
    image: str | None = None,
    temperature: float = 0.2,
):
    """Call Gemini and return parsed JSON, or None on any failure."""
    if not ai_enabled():
        _record_error("No GEMINI_API_KEY set - running in local fallback mode.")
        return None

    parts = [{"text": user_text}]
    mime, data = _split_data_url(image or "")
    if mime and data:
        parts.append({"inline_data": {"mime_type": mime, "data": data}})

    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": temperature,
            "responseMimeType": "application/json",
            "maxOutputTokens": 2048,
        },
    }
    url = f"{GEMINI_BASE_URL}/models/{GEMINI_MODEL}:generateContent"

    try:
        async with httpx.AsyncClient(timeout=AI_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                url,
                params={"key": GEMINI_API_KEY},
                json=payload,
                headers={"Content-Type": "application/json"},
            )
        if resp.status_code != 200:
            _record_error(f"Gemini HTTP {resp.status_code}: {resp.text[:200]}")
            return None
        body = resp.json()
        candidates = body.get("candidates") or []
        if not candidates:
            _record_error("Gemini returned no candidates (possibly blocked by safety).")
            return None
        chunks = candidates[0].get("content", {}).get("parts", [])
        text = "".join(c.get("text", "") for c in chunks)
        parsed = parse_json_loose(text)
        if parsed is None:
            _record_error(f"Gemini returned non-JSON output: {text[:160]}")
            return None
        LAST_ERROR["message"] = ""
        LAST_ERROR["at"] = ""
        return parsed
    except httpx.TimeoutException:
        _record_error(f"Gemini timed out after {AI_TIMEOUT_SECONDS:.0f}s.")
        return None
    except Exception as exc:  # noqa: BLE001 - never let AI break the request
        _record_error(f"{type(exc).__name__}: {exc}")
        return None
