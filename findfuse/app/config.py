"""Central configuration. Everything you may want to change lives here."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Load simple KEY=VALUE pairs from .env without requiring python-dotenv."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, val)


_load_dotenv(BASE_DIR / ".env")

# ---------------------------------------------------------------------------
# AI settings  <-- change the model name HERE (one place only)
# ---------------------------------------------------------------------------
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
GEMINI_BASE_URL = os.getenv(
    "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"
)
AI_TIMEOUT_SECONDS = float(os.getenv("AI_TIMEOUT_SECONDS", "25"))

# ---------------------------------------------------------------------------
# App settings
# ---------------------------------------------------------------------------
DB_PATH = os.getenv("FINDIT_DB", "/tmp/findit.db" if os.getenv("VERCEL") else str(BASE_DIR / "findit.db"))
MIN_MATCH_CONFIDENCE = int(os.getenv("MIN_MATCH_CONFIDENCE", "50"))
MAX_MATCHES = 3
SEED_ON_START = os.getenv("FINDIT_SEED", "1") != "0"


def ai_enabled() -> bool:
    """True when a Gemini key is configured (otherwise we run in local mode)."""
    return bool(GEMINI_API_KEY)
