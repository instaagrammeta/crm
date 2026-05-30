"""The public-facing bot users talk to in Telegram.

Responsibilities:
  * `/start` → upsert user, send a localised welcome with a `WebApp` button
    that opens the Mini App.
  * `notify_logged_out(uid)` — called by manager/watchdog when a user's
    userbot session disappears, so we can DM them to re-login.

Runs in its own asyncio loop on a dedicated thread, exposed through
`start_in_background()`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)

from .. import db
from ..config import BOT_TOKEN, PUBLIC_BASE_URL

log = logging.getLogger("aiogram-bot")

I18N_DIR = Path(__file__).resolve().parent.parent / "i18n"


def _load_i18n() -> dict[str, dict]:
    out = {}
    for lang in ("tj", "ru", "en"):
        p = I18N_DIR / f"{lang}.json"
        if p.exists():
            with open(p, "r", encoding="utf-8") as f:
                out[lang] = json.load(f)
    return out


_I18N = _load_i18n()


def _t(lang: str, key: str, **fmt) -> str:
    bundle = _I18N.get(lang) or _I18N.get("en") or {}
    msg = bundle.get(key, key)
    if fmt:
        try:
            return msg.format(**fmt)
        except (KeyError, IndexError):
            return msg
    return msg


_loop: asyncio.AbstractEventLoop | None = None
_bot: Bot | None = None
_thread: threading.Thread | None = None


def _miniapp_url() -> str:
    return f"{PUBLIC_BASE_URL.rstrip('/')}/miniapp"


def _build_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=_t(lang, "open_miniapp"),
                    web_app=WebAppInfo(url=_miniapp_url()),
                )
            ]
        ]
    )


async def _on_start(message: Message):
    user = message.from_user
    if not user:
        return
    db.upsert_user(
        user.id,
        username=user.username,
        first_name=user.first_name,
    )
    existing = db.get_user(user.id)
    lang = (existing or {}).get("language") or "tj"
    text = _t(lang, "welcome", name=user.first_name or "")
    await message.answer(text, reply_markup=_build_kb(lang))


def _build_dp() -> Dispatcher:
    dp = Dispatcher()
    dp.message.register(_on_start, CommandStart())

    async def _help(message: Message):
        u = db.get_user(message.from_user.id) or {}
        lang = u.get("language", "tj")
        await message.answer(_t(lang, "help"), reply_markup=_build_kb(lang))

    dp.message.register(_help, F.text.in_({"/help", "/menu"}))
    return dp


async def _amain():
    global _bot
    if not BOT_TOKEN:
        log.warning("BOT_TOKEN is empty — public bot will not start")
        return
    _bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = _build_dp()
    log.info("aiogram bot polling started")
    await dp.start_polling(_bot, allowed_updates=dp.resolve_used_update_types())


def start_in_background() -> None:
    global _loop, _thread
    if _thread is not None:
        return

    def _runner():
        global _loop
        _loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_loop)
        try:
            _loop.run_until_complete(_amain())
        except Exception as e:  # noqa: BLE001
            log.exception("aiogram crashed: %s", e)

    _thread = threading.Thread(target=_runner, name="aiogram", daemon=True)
    _thread.start()


# ----------------------------------------------------------------- callable
def notify_logged_out(uid: int) -> None:
    """Best-effort DM to the user telling them to re-link their account."""
    if _bot is None or _loop is None:
        return
    user = db.get_user(uid) or {}
    lang = user.get("language", "tj")
    text = _t(lang, "session_lost")

    async def _send():
        try:
            await _bot.send_message(uid, text, reply_markup=_build_kb(lang))
        except Exception as e:  # noqa: BLE001
            log.debug("DM failed for %s: %s", uid, e)

    asyncio.run_coroutine_threadsafe(_send(), _loop)


def notify_text(uid: int, text: str) -> None:
    if _bot is None or _loop is None:
        return

    async def _send():
        try:
            await _bot.send_message(uid, text)
        except Exception as e:  # noqa: BLE001
            log.debug("DM failed for %s: %s", uid, e)

    asyncio.run_coroutine_threadsafe(_send(), _loop)
