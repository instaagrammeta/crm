"""Flask application factory."""
from __future__ import annotations

import json
from pathlib import Path

from flask import Flask, jsonify, render_template

from . import db
from .api.admin import bp as admin_bp
from .api.miniapp import bp as miniapp_bp
from .config import FLASK_SECRET_KEY, PUBLIC_BASE_URL

ROOT = Path(__file__).resolve().parent
I18N_DIR = ROOT / "i18n"


def _load_i18n() -> dict:
    out = {}
    for lang in ("tj", "ru", "en"):
        p = I18N_DIR / f"{lang}.json"
        if p.exists():
            with open(p, "r", encoding="utf-8") as f:
                out[lang] = json.load(f)
    return out


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=str(ROOT / "templates"),
        static_folder=str(ROOT / "static"),
        static_url_path="/static",
    )
    app.config["SECRET_KEY"] = FLASK_SECRET_KEY

    # Force the SQLite schema to materialise on first import.
    db.get_conn()

    app.register_blueprint(miniapp_bp)
    app.register_blueprint(admin_bp)

    i18n = _load_i18n()

    @app.get("/")
    def index():
        return render_template(
            "miniapp.html",
            base_url=PUBLIC_BASE_URL,
            i18n_json=json.dumps(i18n, ensure_ascii=False),
        )

    @app.get("/miniapp")
    def miniapp():
        return render_template(
            "miniapp.html",
            base_url=PUBLIC_BASE_URL,
            i18n_json=json.dumps(i18n, ensure_ascii=False),
        )

    @app.get("/admin")
    def admin():
        return render_template("admin/index.html", base_url=PUBLIC_BASE_URL)

    @app.get("/admin/login")
    def admin_login():
        return render_template("admin/login.html", base_url=PUBLIC_BASE_URL)

    @app.get("/healthz")
    def healthz():
        return jsonify({"ok": True})

    return app
