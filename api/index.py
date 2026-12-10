"""Vercel entry point for the FindFuse FastAPI application."""
from pathlib import Path
import sys

PROJECT_DIR = Path(__file__).resolve().parent.parent / "findfuse"
sys.path.insert(0, str(PROJECT_DIR))

from app.main import app  # noqa: E402
