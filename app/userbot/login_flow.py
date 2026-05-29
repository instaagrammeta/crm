"""Phone → code → 2FA login orchestrator.

Telethon's `client.send_code_request()` returns a `phone_code_hash` that has to
be threaded back into `client.sign_in(...)`. To use this from a stateless HTTP
API we keep one `TelegramClient` instance alive in memory per user during the
login flow, indexed by `tg_user_id`.

State is also mirrored to SQLite (`login_flows` table) so the Mini App can
recover after a refresh.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from telethon import TelegramClient
from telethon.errors import (
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    SessionPasswordNeededError,
    PasswordHashInvalidError,
    FloodWaitError,
)

from .. import db
from ..config import MAX_USERS_PER_API_HASH, SESSIONS_DIR

log = logging.getLogger("login")


@dataclass
class LoginSession:
    client: TelegramClient
    api_hash_id: int
    phone: str
    phone_code_hash: str | None = None


class LoginManager:
    """Thread-safe in-memory cache of mid-flight login sessions."""

    def __init__(self) -> None:
        self._sessions: dict[int, LoginSession] = {}
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None
        self._loop_ready = threading.Event()

    # ------------------------------------------------------------------
    # background event loop — Telethon needs an asyncio loop, but Flask
    # request handlers are sync. We run a dedicated loop in a background
    # thread and submit coroutines with `run_coroutine_threadsafe`.
    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._loop is not None:
            return
        self._loop_thread = threading.Thread(
            target=self._loop_main, name="login-loop", daemon=True
        )
        self._loop_thread.start()
        self._loop_ready.wait()

    def _loop_main(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop_ready.set()
        self._loop.run_forever()

    def _run(self, coro):
        if self._loop is None:
            self.start()
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=60)

    # ------------------------------------------------------------------
    def _session_path(self, tg_user_id: int) -> str:
        return str(Path(SESSIONS_DIR) / f"user_{tg_user_id}.session")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def begin(self, tg_user_id: int, phone: str) -> dict:
        """Allocate an api_hash from the pool and request the SMS code."""
        cred = db.pick_api_hash(MAX_USERS_PER_API_HASH)
        if not cred:
            return {"ok": False, "error": "no_api_hash_available"}

        # If the user had a previous flow, drop it.
        self.cancel(tg_user_id)

        client = TelegramClient(
            self._session_path(tg_user_id), cred["api_id"], cred["api_hash"]
        )

        async def _do():
            await client.connect()
            try:
                sent = await client.send_code_request(phone)
            except PhoneNumberInvalidError:
                await client.disconnect()
                return {"ok": False, "error": "phone_invalid"}
            except FloodWaitError as e:
                await client.disconnect()
                return {"ok": False, "error": "flood_wait", "seconds": e.seconds}
            return {"ok": True, "phone_code_hash": sent.phone_code_hash}

        result = self._run(_do())
        if not result.get("ok"):
            return result

        with self._lock:
            self._sessions[tg_user_id] = LoginSession(
                client=client,
                api_hash_id=cred["id"],
                phone=phone,
                phone_code_hash=result["phone_code_hash"],
            )

        db.save_login_flow(
            tg_user_id,
            api_hash_id=cred["id"],
            phone=phone,
            phone_code_hash=result["phone_code_hash"],
            state="awaiting_code",
            error=None,
        )
        db.upsert_user(
            tg_user_id,
            phone=phone,
            api_hash_id=cred["id"],
            session_status="code_sent",
        )
        return {"ok": True, "state": "awaiting_code"}

    def submit_code(self, tg_user_id: int, code: str) -> dict:
        with self._lock:
            sess = self._sessions.get(tg_user_id)
        if not sess:
            return {"ok": False, "error": "no_active_login"}

        async def _do():
            try:
                await sess.client.sign_in(
                    phone=sess.phone,
                    code=code,
                    phone_code_hash=sess.phone_code_hash,
                )
            except SessionPasswordNeededError:
                return {"ok": False, "needs_password": True}
            except PhoneCodeInvalidError:
                return {"ok": False, "error": "code_invalid"}
            except FloodWaitError as e:
                return {"ok": False, "error": "flood_wait", "seconds": e.seconds}
            return {"ok": True}

        result = self._run(_do())
        if result.get("needs_password"):
            db.save_login_flow(
                tg_user_id,
                api_hash_id=sess.api_hash_id,
                phone=sess.phone,
                phone_code_hash=sess.phone_code_hash,
                state="awaiting_password",
                error=None,
            )
            db.set_user_status(tg_user_id, "password_required")
            return {"ok": True, "state": "awaiting_password"}

        if not result.get("ok"):
            db.save_login_flow(
                tg_user_id,
                api_hash_id=sess.api_hash_id,
                phone=sess.phone,
                phone_code_hash=sess.phone_code_hash,
                state="error",
                error=result.get("error"),
            )
            return result

        return self._finalize(tg_user_id)

    def submit_password(self, tg_user_id: int, password: str) -> dict:
        with self._lock:
            sess = self._sessions.get(tg_user_id)
        if not sess:
            return {"ok": False, "error": "no_active_login"}

        async def _do():
            try:
                await sess.client.sign_in(password=password)
            except PasswordHashInvalidError:
                return {"ok": False, "error": "password_invalid"}
            except FloodWaitError as e:
                return {"ok": False, "error": "flood_wait", "seconds": e.seconds}
            return {"ok": True}

        result = self._run(_do())
        if not result.get("ok"):
            return result
        return self._finalize(tg_user_id)

    def _finalize(self, tg_user_id: int) -> dict:
        with self._lock:
            sess = self._sessions.pop(tg_user_id, None)
        if not sess:
            return {"ok": False, "error": "no_active_login"}

        async def _do():
            me = await sess.client.get_me()
            await sess.client.disconnect()
            return me

        me = self._run(_do())
        db.upsert_user(
            tg_user_id,
            username=getattr(me, "username", None),
            first_name=getattr(me, "first_name", None),
            phone=sess.phone,
            api_hash_id=sess.api_hash_id,
            session_status="active",
        )
        db.clear_login_flow(tg_user_id)

        # Hand off to the manager — imported lazily to avoid a circular import.
        from . import manager as ub_manager
        ub_manager.MANAGER.start_user(tg_user_id)

        return {"ok": True, "state": "done"}

    def cancel(self, tg_user_id: int) -> None:
        with self._lock:
            sess = self._sessions.pop(tg_user_id, None)
        if sess:
            async def _do():
                try:
                    await sess.client.disconnect()
                except Exception:  # noqa: BLE001
                    pass
            try:
                self._run(_do())
            except Exception:  # noqa: BLE001
                pass
        db.clear_login_flow(tg_user_id)


LOGIN = LoginManager()
