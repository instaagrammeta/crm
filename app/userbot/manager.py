"""Userbot worker pool.

Each platform user gets their own OS subprocess running `template.py`. We use
subprocesses (not threads) for two reasons:

  1. Telethon keeps a SQLite-backed session per client; running them in the
     same interpreter would mean serialising every operation through one
     loop — fine for tens of users, painful for hundreds.
  2. If one user's bot crashes (e.g. a Telegram protocol oddity), we want it
     not to take down everyone else's.

The manager:
  * spawns / restarts / stops workers,
  * watches a NDJSON `notify_path` per worker for `logged_out` events and
    `message` heartbeats (used to bump per-user message counters),
  * exposes a synchronous API that the Flask side can call directly.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import db
from ..config import RUNTIME_DIR, SESSIONS_DIR

log = logging.getLogger("manager")


def _settings_path(uid: int) -> Path:
    p = RUNTIME_DIR / f"user_{uid}"
    p.mkdir(parents=True, exist_ok=True)
    return p / "settings.json"


def _notify_path(uid: int) -> Path:
    p = RUNTIME_DIR / f"user_{uid}"
    p.mkdir(parents=True, exist_ok=True)
    return p / "events.ndjson"


def _session_path(uid: int) -> str:
    return str(Path(SESSIONS_DIR) / f"user_{uid}.session")


def write_settings(uid: int) -> None:
    """Materialise the current DB settings into the worker's JSON file."""
    user = db.get_user(uid)
    if not user:
        return
    payload = {
        **user["settings"],
        "paused": user["paused"],
        "paused_chats": db.list_pause_chats(uid),
    }
    path = _settings_path(uid)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, path)


class WorkerManager:
    def __init__(self) -> None:
        self._procs: dict[int, subprocess.Popen] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._reaper: threading.Thread | None = None

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        # Auto-start workers for every active user on boot.
        for u in db.list_users(limit=10_000):
            if u["session_status"] == "active":
                self.start_user(u["tg_user_id"])
        self._reaper = threading.Thread(
            target=self._reap_loop, name="worker-reaper", daemon=True
        )
        self._reaper.start()

    def shutdown(self) -> None:
        self._stop.set()
        with self._lock:
            for uid, proc in list(self._procs.items()):
                self._terminate(proc)
            self._procs.clear()

    # ------------------------------------------------------------- per-user
    def start_user(self, uid: int) -> bool:
        user = db.get_user(uid)
        if not user or not user.get("api_hash_id"):
            return False
        cred = db.get_api_hash(user["api_hash_id"])
        if not cred:
            return False
        if not Path(_session_path(uid)).exists():
            log.warning("session file missing for %s", uid)
            db.set_user_status(uid, "logged_out")
            return False

        write_settings(uid)

        with self._lock:
            old = self._procs.get(uid)
            if old and old.poll() is None:
                self._terminate(old)

            env = {
                **os.environ,
                "UB_API_ID": str(cred["api_id"]),
                "UB_API_HASH": cred["api_hash"],
                "UB_SESSION_PATH": _session_path(uid),
                "UB_SETTINGS_PATH": str(_settings_path(uid)),
                "UB_OWNER_ID": str(uid),
                "UB_NOTIFY_PATH": str(_notify_path(uid)),
                "PYTHONUNBUFFERED": "1",
            }
            proc = subprocess.Popen(
                [sys.executable, "-m", "app.userbot.template"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._procs[uid] = proc

        db.set_user_status(uid, "active")
        log.info("started worker pid=%s for uid=%s", proc.pid, uid)
        return True

    def stop_user(self, uid: int) -> None:
        with self._lock:
            proc = self._procs.pop(uid, None)
        if proc:
            self._terminate(proc)
        log.info("stopped worker for uid=%s", uid)

    def restart_user(self, uid: int) -> bool:
        self.stop_user(uid)
        return self.start_user(uid)

    def is_running(self, uid: int) -> bool:
        with self._lock:
            proc = self._procs.get(uid)
        return bool(proc and proc.poll() is None)

    def push_settings(self, uid: int) -> None:
        write_settings(uid)

    # ------------------------------------------------------------- internals
    def _terminate(self, proc: subprocess.Popen) -> None:
        try:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
        except OSError:
            pass

    def _reap_loop(self) -> None:
        """Tail every user's events.ndjson file + clean up dead processes."""
        offsets: dict[int, int] = {}
        while not self._stop.is_set():
            with self._lock:
                snapshot = list(self._procs.items())

            for uid, proc in snapshot:
                # crash detection
                if proc.poll() is not None:
                    log.warning("worker for uid=%s exited rc=%s", uid, proc.returncode)
                    with self._lock:
                        self._procs.pop(uid, None)
                    user = db.get_user(uid)
                    if user and user["session_status"] == "active":
                        # mark suspect; the watchdog will validate the session.
                        db.set_user_status(uid, "logged_out")
                    continue

                # tail events.ndjson
                path = _notify_path(uid)
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        f.seek(offsets.get(uid, 0))
                        for line in f:
                            self._handle_event(uid, line)
                        offsets[uid] = f.tell()
                except FileNotFoundError:
                    pass

            time.sleep(2)

    def _handle_event(self, uid: int, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            return
        kind = evt.get("event")
        if kind == "message":
            db.bump_stats(uid)
        elif kind == "logged_out":
            log.info("uid=%s reported logged_out", uid)
            db.set_user_status(uid, "logged_out")
            self.stop_user(uid)
            # notify via the public bot
            try:
                from ..tg_bot import bot as _bot
                _bot.notify_logged_out(uid)
            except Exception as e:  # noqa: BLE001
                log.debug("notify failed: %s", e)


MANAGER = WorkerManager()
