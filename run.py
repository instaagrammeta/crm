"""Entrypoint: brings up Flask + aiogram + userbot manager + watchdog."""
from __future__ import annotations

import logging
import signal
import sys

from app.config import FLASK_HOST, FLASK_PORT
from app.server import create_app
from app.tg_bot import bot as aiogram_bot
from app.userbot.login_flow import LOGIN
from app.userbot.manager import MANAGER
from app.userbot.watchdog import WATCHDOG


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    log = logging.getLogger("entry")

    LOGIN.start()
    MANAGER.start()
    WATCHDOG.start()
    aiogram_bot.start_in_background()

    app = create_app()

    def _shutdown(*_a):
        log.info("shutting down...")
        try:
            WATCHDOG.stop()
        except Exception:
            pass
        try:
            MANAGER.shutdown()
        except Exception:
            pass
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    log.info("Flask listening on %s:%s", FLASK_HOST, FLASK_PORT)
    app.run(host=FLASK_HOST, port=FLASK_PORT, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
