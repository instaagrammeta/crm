"""Centralised configuration loaded from environment variables / .env."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _env(key: str, default: str | None = None, *, required: bool = False) -> str:
    val = os.getenv(key, default)
    if required and not val:
        raise RuntimeError(f"Environment variable {key} is required")
    return val or ""


# ----- Flask -------------------------------------------------------------
FLASK_SECRET_KEY = _env("FLASK_SECRET_KEY", "dev-secret-change-me")
FLASK_HOST = _env("FLASK_HOST", "0.0.0.0")
FLASK_PORT = int(_env("FLASK_PORT", "8000"))
PUBLIC_BASE_URL = _env("PUBLIC_BASE_URL", "http://localhost:8000")

# ----- Aiogram bot -------------------------------------------------------
BOT_TOKEN = _env("BOT_TOKEN", "")

# ----- Admin -------------------------------------------------------------
ADMIN_USERNAME = _env("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD_HASH = _env("ADMIN_PASSWORD_HASH", "")
ADMIN_JWT_SECRET = _env("ADMIN_JWT_SECRET", FLASK_SECRET_KEY)

# ----- Paths -------------------------------------------------------------
DATA_DIR = Path(_env("DATA_DIR", str(ROOT / "app" / "data")))
SESSIONS_DIR = Path(_env("SESSIONS_DIR", str(DATA_DIR / "sessions")))
RUNTIME_DIR = Path(_env("RUNTIME_DIR", str(ROOT / "app" / "runtime")))
LOG_DIR = Path(_env("LOG_DIR", str(DATA_DIR / "logs")))

for p in (DATA_DIR, SESSIONS_DIR, RUNTIME_DIR, LOG_DIR):
    p.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "app.db"

# ----- Pool --------------------------------------------------------------
MAX_USERS_PER_API_HASH = int(_env("MAX_USERS_PER_API_HASH", "15"))
