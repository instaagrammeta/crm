"""Admin authentication: bcrypt password + JWT cookie."""
from __future__ import annotations

import time
from functools import wraps

import bcrypt
import jwt
from flask import g, jsonify, request

from ..config import ADMIN_JWT_SECRET, ADMIN_PASSWORD_HASH, ADMIN_USERNAME

JWT_TTL = 12 * 3600  # 12h
JWT_ALG = "HS256"
COOKIE_NAME = "admin_token"


def check_credentials(username: str, password: str) -> bool:
    if not ADMIN_PASSWORD_HASH:
        return False
    if username != ADMIN_USERNAME:
        return False
    try:
        return bcrypt.checkpw(password.encode(), ADMIN_PASSWORD_HASH.encode())
    except (ValueError, TypeError):
        return False


def issue_token(username: str) -> str:
    payload = {
        "sub": username,
        "iat": int(time.time()),
        "exp": int(time.time()) + JWT_TTL,
        "scope": "admin",
    }
    return jwt.encode(payload, ADMIN_JWT_SECRET, algorithm=JWT_ALG)


def verify_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, ADMIN_JWT_SECRET, algorithms=[JWT_ALG])
    except jwt.PyJWTError:
        return None


def require_admin(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        token = request.cookies.get(COOKIE_NAME) or ""
        if not token:
            auth = request.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                token = auth[7:]
        payload = verify_token(token) if token else None
        if not payload or payload.get("scope") != "admin":
            return jsonify({"error": "unauthorized"}), 401
        g.admin = payload
        return view(*args, **kwargs)

    return wrapper
