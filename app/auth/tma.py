"""Telegram Mini App `initData` verification.

Spec: https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app

The Mini App, when opened, sends `window.Telegram.WebApp.initData` (a URL-
encoded query string) to the backend. We must verify the HMAC signature
against the bot token. Once verified, we trust the contained `user`.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from functools import wraps
from urllib.parse import parse_qsl

from flask import g, jsonify, request

from ..config import BOT_TOKEN

MAX_INIT_DATA_AGE = 24 * 3600  # 24 hours


def _secret_key(bot_token: str) -> bytes:
    return hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()


def verify_init_data(init_data: str, bot_token: str = BOT_TOKEN) -> dict | None:
    """Return the parsed payload (dict with `user`, `auth_date`, ...) or None."""
    if not init_data or not bot_token:
        return None

    try:
        pairs = parse_qsl(init_data, keep_blank_values=True)
    except ValueError:
        return None

    data: dict[str, str] = dict(pairs)
    received_hash = data.pop("hash", None)
    if not received_hash:
        return None

    # Build the data-check-string: keys sorted alphabetically, joined with \n.
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    expected = hmac.new(
        _secret_key(bot_token), data_check_string.encode(), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected, received_hash):
        return None

    # Reject stale payloads.
    try:
        auth_date = int(data.get("auth_date", "0"))
    except ValueError:
        return None
    if auth_date and time.time() - auth_date > MAX_INIT_DATA_AGE:
        return None

    user = None
    if "user" in data:
        try:
            user = json.loads(data["user"])
        except json.JSONDecodeError:
            user = None

    return {
        "raw": data,
        "auth_date": auth_date,
        "user": user,
    }


def require_tma(view):
    """Flask decorator: extracts and verifies the Mini App initData.

    The frontend sends it via the `Authorization: tma <initData>` header.
    On success, `g.tma_user` is the parsed Telegram user dict.
    """

    @wraps(view)
    def wrapper(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        if not header.startswith("tma "):
            return jsonify({"error": "missing initData"}), 401
        init_data = header[4:]
        payload = verify_init_data(init_data)
        if not payload or not payload.get("user"):
            return jsonify({"error": "invalid initData"}), 401
        g.tma_user = payload["user"]
        return view(*args, **kwargs)

    return wrapper
