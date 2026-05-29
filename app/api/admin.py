"""Admin API: login + users + sessions + api_hash pool + global stats."""
from __future__ import annotations

from flask import Blueprint, g, jsonify, make_response, request

from .. import db
from ..auth.admin import (
    COOKIE_NAME,
    JWT_TTL,
    check_credentials,
    issue_token,
    require_admin,
)
from ..userbot import manager as ub_manager

bp = Blueprint("admin_api", __name__, url_prefix="/api/admin")


@bp.post("/login")
def login():
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    if not check_credentials(username, password):
        return jsonify({"error": "bad_credentials"}), 401
    token = issue_token(username)
    resp = make_response(jsonify({"ok": True}))
    resp.set_cookie(
        COOKIE_NAME,
        token,
        max_age=JWT_TTL,
        httponly=True,
        samesite="Lax",
        secure=request.is_secure,
    )
    return resp


@bp.post("/logout")
def logout():
    resp = make_response(jsonify({"ok": True}))
    resp.delete_cookie(COOKIE_NAME)
    return resp


@bp.get("/me")
@require_admin
def me():
    return jsonify({"username": g.admin["sub"]})


@bp.get("/stats")
@require_admin
def stats():
    return jsonify(db.global_stats())


# -------------------------------------------------------------------- users
@bp.get("/users")
@require_admin
def list_users():
    limit = min(int(request.args.get("limit", 100)), 1000)
    offset = max(int(request.args.get("offset", 0)), 0)
    rows = db.list_users(limit=limit, offset=offset)
    out = []
    for u in rows:
        s = db.get_stats(u["tg_user_id"])
        out.append(
            {
                **{k: v for k, v in u.items() if k != "settings"},
                "settings": u["settings"],
                "messages": s.get("messages", 0),
                "last_active": s.get("last_active"),
                "running": ub_manager.MANAGER.is_running(u["tg_user_id"]),
            }
        )
    return jsonify({"items": out, "total": db.count_users()})


@bp.post("/users/<int:uid>/stop")
@require_admin
def stop_user(uid: int):
    ub_manager.MANAGER.stop_user(uid)
    db.set_user_status(uid, "logged_out")
    return jsonify({"ok": True})


@bp.post("/users/<int:uid>/start")
@require_admin
def start_user(uid: int):
    ok = ub_manager.MANAGER.start_user(uid)
    return jsonify({"ok": ok})


@bp.post("/users/<int:uid>/restart")
@require_admin
def restart_user(uid: int):
    ok = ub_manager.MANAGER.restart_user(uid)
    return jsonify({"ok": ok})


@bp.delete("/users/<int:uid>")
@require_admin
def delete_user(uid: int):
    ub_manager.MANAGER.stop_user(uid)
    db.delete_user(uid)
    return jsonify({"ok": True})


# ------------------------------------------------------------ api_hash pool
@bp.get("/api-hashes")
@require_admin
def list_api_hashes():
    return jsonify({"items": db.list_api_hashes()})


@bp.post("/api-hashes")
@require_admin
def add_api_hash():
    body = request.get_json(silent=True) or {}
    try:
        api_id = int(body["api_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "bad_api_id"}), 400
    api_hash = (body.get("api_hash") or "").strip()
    if len(api_hash) < 10:
        return jsonify({"error": "bad_api_hash"}), 400
    label = (body.get("label") or "").strip() or None
    new_id = db.add_api_hash(api_id, api_hash, label)
    return jsonify({"ok": True, "id": new_id})


@bp.delete("/api-hashes/<int:hid>")
@require_admin
def delete_api_hash(hid: int):
    db.delete_api_hash(hid)
    return jsonify({"ok": True})


@bp.post("/api-hashes/<int:hid>/toggle")
@require_admin
def toggle_api_hash(hid: int):
    body = request.get_json(silent=True) or {}
    enabled = bool(body.get("enabled", True))
    db.toggle_api_hash(hid, enabled)
    return jsonify({"ok": True})
