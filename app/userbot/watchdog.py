"""Periodically verifies that every "active" user's Telethon session is
actually still authorised. If Telegram revoked it (the user logged the userbot
out from their device list, or it was banned, etc.) we update the DB and
notify the user via the public bot.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path

from telethon import TelegramClient

from .. import db
from ..config import SESSIONS_DIR
from . import manager as ub_manager

log = logging.getLogger("watchdog")
INTERVAL = 5 * 60  # 5 minutes


class Watchdog:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="watchdog", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001
                log.exception("watchdog tick failed: %s", e)
            self._stop.wait(INTERVAL)

    def _tick(self) -> None:
        users = db.list_users(limit=10_000)
        for u in users:
            if u["session_status"] != "active":
                continue
            uid = u["tg_user_id"]
            cred = db.get_api_hash(u["api_hash_id"]) if u.get("api_hash_id") else None
            if not cred:
                continue
            session = Path(SESSIONS_DIR) / f"user_{uid}.session"
            if not session.exists():
                self._mark_logged_out(uid)
                continue

            ok = self._check(cred["api_id"], cred["api_hash"], str(session))
            if not ok:
                self._mark_logged_out(uid)

    def _check(self, api_id: int, api_hash: str, session_path: str) -> bool:
        async def _run():
            client = TelegramClient(session_path, api_id, api_hash)
            try:
                await client.connect()
                if not await client.is_user_authorized():
                    return False
                await client.get_me()
                return True
            except Exception:  # noqa: BLE001
                return False
            finally:
                try:
                    await client.disconnect()
                except Exception:  # noqa: BLE001
                    pass

        try:
            return asyncio.run(_run())
        except Exception:  # noqa: BLE001
            return False

    def _mark_logged_out(self, uid: int) -> None:
        log.warning("session for uid=%s is gone", uid)
        db.set_user_status(uid, "logged_out")
        ub_manager.MANAGER.stop_user(uid)
        try:
            from ..tg_bot import bot as _bot
            _bot.notify_logged_out(uid)
        except Exception as e:  # noqa: BLE001
            log.debug("notify failed: %s", e)


WATCHDOG = Watchdog()
