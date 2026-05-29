"""HTTP API consumed by the Mini App (Vue 3 SPA in templates/miniapp.html).

Every endpoint requires a valid `Authorization: tma <initData>` header — the
`require_tma` decorator extracts and validates the Telegram Mini App init data
HMAC, and exposes the trusted user dict on `flask.g.tma_user`.
"""
from __future__ import annotations

import time
from flask import Blueprint, g, jsonify, request

from .. import db
from ..auth.tma import require_tma
from ..userbot import manager as ub_manager
from ..userbot.fonts import ANIMATION_STYLES, FONT_LIST, beautify
from ..userbot.login_flow import LOGIN

bp = Blueprint("miniapp_api", __name__, url_prefix="/api/miniapp")


def _public_user(uid: int) -> dict:
    user = db.get_user(uid)
    stats = db.get_stats(uid)
    return {
        "tg_user_id": uid,
        "phone": (user or {}).get("phone"),
        "session_status": (user or {}).get("session_status", "pending"),
        "language": (user or {}).get("language", "tj"),
        "settings": (user or {}).get("settings", {}),
        "paused": bool((user or {}).get("paused", False)),
        "stats": {
            "messages": stats.get("messages", 0),
            "last_active": stats.get("last_active"),
        },
        "running": ub_manager.MANAGER.is_running(uid),
    }


@bp.get("/me")
@require_tma
def me():
    tg = g.tma_user
    uid = int(tg["id"])
    db.upsert_user(
        uid,
        username=tg.get("username"),
        first_name=tg.get("first_name"),
    )
    return jsonify(_public_user(uid))


@bp.get("/meta")
@require_tma
def meta():
    return jsonify(
        {
            "fonts": FONT_LIST,
            "styles": ANIMATION_STYLES,
            "preview": {
                f: beautify("Sample text 123 — Намуна", f) for f in FONT_LIST
            },
        }
    )


@bp.post("/language")
@require_tma
def set_language():
    body = request.get_json(silent=True) or {}
    lang = (body.get("language") or "").strip().lower()
    if lang not in ("tj", "ru", "en"):
        return jsonify({"error": "bad_language"}), 400
    uid = int(g.tma_user["id"])
    db.set_user_language(uid, lang)
    return jsonify({"ok": True})


# ---------------------------------------------------------------- login flow
@bp.post("/login/start")
@require_tma
def login_start():
    body = request.get_json(silent=True) or {}
    phone = (body.get("phone") or "").strip()
    if len(phone) < 6:
        return jsonify({"error": "phone_invalid"}), 400
    uid = int(g.tma_user["id"])
    db.upsert_user(
        uid,
        username=g.tma_user.get("username"),
        first_name=g.tma_user.get("first_name"),
    )
    result = LOGIN.begin(uid, phone)
    if not result.get("ok"):
        code = result.get("error", "error")
        if code == "no_api_hash_available":
            return jsonify({"error": "no_pool"}), 503
        return jsonify({"error": code, "details": result}), 400
    return jsonify({"ok": True, "state": result["state"]})


@bp.post("/login/code")
@require_tma
def login_code():
    body = request.get_json(silent=True) or {}
    code = (body.get("code") or "").strip()
    if not code.isdigit() or not (4 <= len(code) <= 8):
        return jsonify({"error": "code_invalid"}), 400
    uid = int(g.tma_user["id"])
    result = LOGIN.submit_code(uid, code)
    if not result.get("ok"):
        return jsonify({"error": result.get("error", "error"), "details": result}), 400
    return jsonify({"ok": True, "state": result["state"]})


@bp.post("/login/password")
@require_tma
def login_password():
    body = request.get_json(silent=True) or {}
    pw = body.get("password") or ""
    if not pw:
        return jsonify({"error": "password_required"}), 400
    uid = int(g.tma_user["id"])
    result = LOGIN.submit_password(uid, pw)
    if not result.get("ok"):
        return jsonify({"error": result.get("error", "error"), "details": result}), 400
    return jsonify({"ok": True, "state": result["state"]})


@bp.post("/login/cancel")
@require_tma
def login_cancel():
    LOGIN.cancel(int(g.tma_user["id"]))
    return jsonify({"ok": True})


# --------------------------------------------------------------------- ops
@bp.post("/settings")
@require_tma
def update_settings():
    body = request.get_json(silent=True) or {}
    uid = int(g.tma_user["id"])
    user = db.get_user(uid)
    if not user:
        return jsonify({"error": "not_found"}), 404

    settings = dict(user["settings"])
    if "font" in body and body["font"] in FONT_LIST:
        settings["font"] = body["font"]
    if "style" in body and body["style"] in ANIMATION_STYLES:
        settings["style"] = body["style"]
    if "speed" in body:
        try:
            settings["speed"] = max(1, min(100, int(body["speed"])))
        except (TypeError, ValueError):
            pass
    if "cursor" in body and isinstance(body["cursor"], str) and body["cursor"]:
        settings["cursor"] = body["cursor"][:8]

    db.set_user_settings(uid, settings)
    if user["session_status"] == "active":
        ub_manager.MANAGER.push_settings(uid)
    return jsonify({"ok": True, "settings": settings})


@bp.post("/pause")
@require_tma
def pause():
    body = request.get_json(silent=True) or {}
    paused = bool(body.get("paused"))
    uid = int(g.tma_user["id"])
    db.set_user_paused(uid, paused)
    if db.get_user(uid)["session_status"] == "active":
        ub_manager.MANAGER.push_settings(uid)
    return jsonify({"ok": True, "paused": paused})


@bp.post("/logout")
@require_tma
def logout():
    """Terminate the user's userbot session (without removing the account)."""
    uid = int(g.tma_user["id"])
    ub_manager.MANAGER.stop_user(uid)
    db.set_user_status(uid, "logged_out")
    return jsonify({"ok": True})
