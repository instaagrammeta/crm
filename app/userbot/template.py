"""The userbot logic — one instance per platform user.

Compared to the original `main.py` this module fixes two issues:

1. **Premium emojis** (`MessageEntityCustomEmoji`) — preserved by re-attaching
   them via `formatting_entities` on every `edit()` call, with the offsets
   recalculated for the partial text being shown at that moment.

2. **Links** — auto-linking only happens on the first send; subsequent edits
   need explicit entities. URLs are detected with a regex, kept as a single
   chunk during the per-character animation (so offsets stay correct), and
   re-attached as `MessageEntityUrl` / `MessageEntityTextUrl` on every edit.

Both protections are unified in `_segment_message()` which splits the source
into a list of *segments*. Each segment is either:

- `("text", str)`            → animated character-by-character
- `("url", str)`             → emitted as a single chunk, kept as a URL entity
- `("emoji", str, doc_id)`   → emitted as a single chunk, kept as a custom-
                                emoji entity

The animator only animates the `text` segments. Whenever it edits the message
it asks `_render(prefix_segments)` to (a) build the visible string and (b)
build the matching list of `formatting_entities` aligned to UTF-16 offsets,
which is what Telegram expects.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import sys
from dataclasses import dataclass, field
from typing import Iterable

from telethon import TelegramClient, events, types
from telethon.errors import (
    AuthKeyUnregisteredError,
    MessageNotModifiedError,
    UserDeactivatedError,
)
from telethon.tl.types import (
    MessageEntityCustomEmoji,
    MessageEntityTextUrl,
    MessageEntityUrl,
)

from .fonts import ANIMATION_STYLES, FONT_LIST, FONTS, NORMAL_LETTERS, beautify

log = logging.getLogger("userbot")

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Settings store: tiny JSON file the worker keeps in sync with the backend.
# The Flask side writes this file when the user changes settings via the Mini
# App — we re-read it on every incoming message to stay current without IPC.
# ---------------------------------------------------------------------------
@dataclass
class Settings:
    font: str = "fancy"
    style: str = "typing"
    speed: int = 50            # 1..100
    cursor: str = "▮"
    paused: bool = False
    paused_chats: list[int] = field(default_factory=list)

    @classmethod
    def load(cls, path: str) -> "Settings":
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return cls(
                font=data.get("font", "fancy"),
                style=data.get("style", "typing"),
                speed=int(data.get("speed", 50)),
                cursor=str(data.get("cursor", "▮")) or "▮",
                paused=bool(data.get("paused", False)),
                paused_chats=[int(x) for x in data.get("paused_chats", [])],
            )
        except (FileNotFoundError, json.JSONDecodeError, ValueError):
            return cls()

    def delay(self) -> float:
        # 1 → slow (~0.5s), 100 → fast (~0.005s)
        s = max(1, min(100, int(self.speed)))
        return (101 - s) / 200


# ---------------------------------------------------------------------------
# Segment model
# ---------------------------------------------------------------------------
@dataclass
class Segment:
    kind: str          # "text" | "url" | "emoji"
    text: str
    document_id: int | None = None      # for "emoji"
    url: str | None = None              # for textUrl style links


def _utf16_len(s: str) -> int:
    """Telegram entity offsets/lengths are in UTF-16 code units."""
    return len(s.encode("utf-16-le")) // 2


def _segment_message(text: str, entities: Iterable | None) -> list[Segment]:
    """Split the raw message into a list of segments.

    The original message text comes paired with `entities` (UTF-16 offsets
    into `text`). We walk the string in Python-character order, but we need
    to keep an eye on the UTF-16 offsets so we can detect when we are inside
    a custom-emoji entity. URL detection is purely regex-based on the textual
    content (so it works whether or not Telegram has already attached an
    entity).
    """
    if not text:
        return []

    entities = list(entities or [])

    # Precompute UTF-16 offsets per Python character index.
    # offsets16[i] = number of UTF-16 code units consumed by text[:i].
    offsets16 = [0]
    for ch in text:
        offsets16.append(offsets16[-1] + (2 if ord(ch) > 0xFFFF else 1))

    # Index custom-emoji ranges by UTF-16 (start_u16, end_u16) → document_id
    custom_emoji = []
    for e in entities:
        if isinstance(e, MessageEntityCustomEmoji):
            custom_emoji.append((e.offset, e.offset + e.length, e.document_id))

    def emoji_at(u16_pos: int) -> tuple[int, int, int] | None:
        for start, end, doc in custom_emoji:
            if start <= u16_pos < end:
                return start, end, doc
        return None

    # Walk character by character, splitting at:
    #  - the start of a custom emoji
    #  - the start of a URL match (regex on the textual content)
    segments: list[Segment] = []
    i = 0
    n = len(text)
    buf: list[str] = []

    def flush_text():
        if buf:
            segments.append(Segment("text", "".join(buf)))
            buf.clear()

    # Pre-find URL matches by Python-char index for fast lookup.
    url_starts: dict[int, tuple[int, str]] = {}
    for m in URL_RE.finditer(text):
        url_starts[m.start()] = (m.end(), m.group(0))

    while i < n:
        # custom emoji?
        u16 = offsets16[i]
        emo = emoji_at(u16)
        if emo:
            start_u16, end_u16, doc = emo
            # find the python-char range matching that u16 range
            j = i
            while j < n and offsets16[j] < end_u16:
                j += 1
            flush_text()
            segments.append(Segment("emoji", text[i:j], document_id=doc))
            i = j
            continue

        # URL?
        if i in url_starts:
            end, url_text = url_starts[i]
            flush_text()
            segments.append(Segment("url", url_text))
            i = end
            continue

        buf.append(text[i])
        i += 1

    flush_text()
    return segments


def _render(prefix: list[Segment], font: str, suffix_text: str = "") -> tuple[str, list]:
    """Build the visible string + entity list for a list of segments.

    `prefix` are fully-emitted segments; `suffix_text` is appended raw at the
    end (used for the cursor or partial in-progress text).
    """
    out_chars: list[str] = []
    entities: list = []
    cursor16 = 0  # UTF-16 cursor position for entity offsets

    for seg in prefix:
        if seg.kind == "text":
            chunk = beautify(seg.text, font)
            out_chars.append(chunk)
            cursor16 += _utf16_len(chunk)
        elif seg.kind == "url":
            chunk = seg.text
            out_chars.append(chunk)
            entities.append(
                MessageEntityUrl(offset=cursor16, length=_utf16_len(chunk))
            )
            cursor16 += _utf16_len(chunk)
        elif seg.kind == "emoji":
            chunk = seg.text
            out_chars.append(chunk)
            entities.append(
                MessageEntityCustomEmoji(
                    offset=cursor16,
                    length=_utf16_len(chunk),
                    document_id=seg.document_id,
                )
            )
            cursor16 += _utf16_len(chunk)

    if suffix_text:
        out_chars.append(suffix_text)
        # the suffix is just the cursor — don't add entities for it.

    return "".join(out_chars), entities


# ---------------------------------------------------------------------------
# Animations
# ---------------------------------------------------------------------------
async def _safe_edit(event, text: str, entities: list):
    try:
        await event.edit(text, formatting_entities=entities or None)
    except MessageNotModifiedError:
        pass
    except Exception as e:  # noqa: BLE001
        log.debug("edit failed: %s", e)


async def _animate_typing(event, segments: list[Segment], settings: Settings):
    cursor = settings.cursor or "▮"
    delay = settings.delay()

    emitted: list[Segment] = []
    # initial: cursor only
    await _safe_edit(event, cursor, [])
    await asyncio.sleep(delay)

    for seg in segments:
        if seg.kind in ("url", "emoji"):
            # whole segment in one tick (preserves clickability + premium)
            emitted.append(seg)
            txt, ents = _render(emitted, settings.font, cursor)
            await _safe_edit(event, txt, ents)
            await asyncio.sleep(delay)
            continue

        # text: one Python character at a time
        partial = ""
        for ch in seg.text:
            partial += ch
            preview = list(emitted) + [Segment("text", partial)]
            txt, ents = _render(preview, settings.font, cursor)
            await _safe_edit(event, txt, ents)
            await asyncio.sleep(delay)
        emitted.append(seg)

    # final: drop the cursor
    txt, ents = _render(emitted, settings.font)
    await _safe_edit(event, txt, ents)


async def _animate_wave(event, segments: list[Segment], settings: Settings):
    # "wave" was effectively the same as typing in the original — keep the
    # behaviour, with the entity-preserving renderer.
    await _animate_typing(event, segments, settings)


async def _animate_random(event, segments: list[Segment], settings: Settings):
    cursor = settings.cursor or "▮"
    delay = settings.delay()
    emitted: list[Segment] = []

    for seg in segments:
        if seg.kind in ("url", "emoji"):
            emitted.append(seg)
            txt, ents = _render(emitted, settings.font, cursor)
            await _safe_edit(event, txt, ents)
            await asyncio.sleep(delay)
            continue

        partial_chars = list(seg.text)
        revealed = ""
        for ch in partial_chars:
            # 3 random "scrambles" before settling
            for _ in range(3):
                scramble = revealed + random.choice(NORMAL_LETTERS)
                preview = list(emitted) + [Segment("text", scramble)]
                txt, ents = _render(preview, settings.font, cursor)
                await _safe_edit(event, txt, ents)
                await asyncio.sleep(delay * 0.3)
            revealed += ch
            preview = list(emitted) + [Segment("text", revealed)]
            txt, ents = _render(preview, settings.font, cursor)
            await _safe_edit(event, txt, ents)
            await asyncio.sleep(delay * 0.5)
        emitted.append(seg)

    txt, ents = _render(emitted, settings.font)
    await _safe_edit(event, txt, ents)


async def _animate_glitch(event, segments: list[Segment], settings: Settings):
    cursor = settings.cursor or "▮"
    delay = settings.delay()
    emitted: list[Segment] = []
    glitch_chars = ["#", "@", "&", "~", "*"]

    for seg in segments:
        if seg.kind in ("url", "emoji"):
            emitted.append(seg)
            txt, ents = _render(emitted, settings.font, cursor)
            await _safe_edit(event, txt, ents)
            await asyncio.sleep(delay)
            continue

        partial = ""
        for ch in seg.text:
            partial += ch
            if random.random() < 0.3:
                glitched = partial + random.choice(glitch_chars)
                preview = list(emitted) + [Segment("text", glitched)]
                txt, ents = _render(preview, settings.font, cursor)
                await _safe_edit(event, txt, ents)
                await asyncio.sleep(delay * 0.3)

            preview = list(emitted) + [Segment("text", partial)]
            txt, ents = _render(preview, settings.font, cursor)
            await _safe_edit(event, txt, ents)
            await asyncio.sleep(delay)
        emitted.append(seg)

    txt, ents = _render(emitted, settings.font)
    await _safe_edit(event, txt, ents)


async def _animate_reveal(event, segments: list[Segment], settings: Settings):
    cursor = settings.cursor or "▮"
    delay = settings.delay()

    # Build the placeholder line: dots for letters, real text for url/emoji.
    placeholder_segs: list[Segment] = []
    for seg in segments:
        if seg.kind == "text":
            placeholder_segs.append(
                Segment("text", "•" * sum(1 for c in seg.text if c.strip()))
            )
        else:
            placeholder_segs.append(seg)

    txt, ents = _render(placeholder_segs, settings.font, cursor)
    await _safe_edit(event, txt, ents)
    await asyncio.sleep(delay * 2)

    emitted: list[Segment] = []
    for idx, seg in enumerate(segments):
        if seg.kind in ("url", "emoji"):
            emitted.append(seg)
            tail = placeholder_segs[idx + 1 :]
            txt, ents = _render(emitted + tail, settings.font, cursor)
            await _safe_edit(event, txt, ents)
            await asyncio.sleep(delay)
            continue

        partial = ""
        for ch in seg.text:
            partial += ch
            tail = placeholder_segs[idx + 1 :]
            preview = list(emitted) + [Segment("text", partial)] + tail
            txt, ents = _render(preview, settings.font, cursor)
            await _safe_edit(event, txt, ents)
            await asyncio.sleep(delay)
        emitted.append(seg)

    txt, ents = _render(emitted, settings.font)
    await _safe_edit(event, txt, ents)


_ANIMATIONS = {
    "typing": _animate_typing,
    "wave": _animate_wave,
    "random": _animate_random,
    "glitch": _animate_glitch,
    "reveal": _animate_reveal,
}


# ---------------------------------------------------------------------------
# Worker entrypoint
# ---------------------------------------------------------------------------
class Userbot:
    """One Userbot instance = one Telethon client tied to one platform user."""

    def __init__(
        self,
        *,
        api_id: int,
        api_hash: str,
        session_path: str,
        owner_id: int,
        settings_path: str,
        on_logged_out: callable | None = None,
        on_message: callable | None = None,
    ):
        self.api_id = api_id
        self.api_hash = api_hash
        self.session_path = session_path
        self.owner_id = owner_id
        self.settings_path = settings_path
        self._on_logged_out = on_logged_out
        self._on_message = on_message
        self.client = TelegramClient(session_path, api_id, api_hash)

    def _settings(self) -> Settings:
        return Settings.load(self.settings_path)

    async def start(self):
        await self.client.connect()
        if not await self.client.is_user_authorized():
            log.warning("session %s is not authorised", self.session_path)
            if self._on_logged_out:
                await _maybe_await(self._on_logged_out(self.owner_id))
            return False

        @self.client.on(events.NewMessage(outgoing=True))
        async def _outgoing(event):
            try:
                await self._handle_outgoing(event)
            except (AuthKeyUnregisteredError, UserDeactivatedError) as e:
                log.warning("session terminated for %s: %s", self.owner_id, e)
                if self._on_logged_out:
                    await _maybe_await(self._on_logged_out(self.owner_id))
                await self.client.disconnect()

        log.info("Userbot online for owner_id=%s", self.owner_id)
        return True

    async def run(self):
        ok = await self.start()
        if not ok:
            return
        await self.client.run_until_disconnected()

    async def _handle_outgoing(self, event):
        text = event.raw_text or ""
        if not text or text.startswith("/"):
            return

        s = self._settings()
        if s.paused:
            return
        if event.chat_id in s.paused_chats:
            return
        if s.font not in FONTS or s.style not in ANIMATION_STYLES:
            return

        segments = _segment_message(text, event.message.entities)
        # Nothing to animate if there is no plain text at all.
        if not any(seg.kind == "text" and seg.text for seg in segments):
            return

        animator = _ANIMATIONS.get(s.style, _animate_typing)
        try:
            await animator(event, segments, s)
        except Exception as e:  # noqa: BLE001
            log.exception("animation error: %s", e)

        if self._on_message:
            await _maybe_await(self._on_message(self.owner_id))


async def _maybe_await(value):
    if asyncio.iscoroutine(value):
        await value


# ---------------------------------------------------------------------------
# When run directly as a subprocess (one process per platform user) we read
# the parameters from environment variables so the parent can supervise us.
# ---------------------------------------------------------------------------
def _main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    api_id = int(os.environ["UB_API_ID"])
    api_hash = os.environ["UB_API_HASH"]
    session_path = os.environ["UB_SESSION_PATH"]
    settings_path = os.environ["UB_SETTINGS_PATH"]
    owner_id = int(os.environ["UB_OWNER_ID"])
    notify_path = os.environ.get("UB_NOTIFY_PATH", "")

    async def on_logged_out(uid):
        if notify_path:
            try:
                with open(notify_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"event": "logged_out", "owner_id": uid}) + "\n")
            except OSError:
                pass

    async def on_message(uid):
        if notify_path:
            try:
                with open(notify_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"event": "message", "owner_id": uid}) + "\n")
            except OSError:
                pass

    bot = Userbot(
        api_id=api_id,
        api_hash=api_hash,
        session_path=session_path,
        settings_path=settings_path,
        owner_id=owner_id,
        on_logged_out=on_logged_out,
        on_message=on_message,
    )

    try:
        asyncio.run(bot.run())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    _main()
