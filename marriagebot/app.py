"""Application bootstrap for the marriage bot."""

from __future__ import annotations

import logging

from pyyapper import Bot, ConfigurationError

from .config import Settings
from .database import Database
from .features import register_features


def main() -> int:
    settings = Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logger = logging.getLogger("marriagebot")

    if not settings.token:
        logger.error(
            "No bot token found. Set YAPPER_BOT_TOKEN (or BOT_TOKEN), "
            "or copy .env.example to .env and fill it in."
        )
        return 2

    try:
        db = Database(settings.db_path)
    except Exception:
        logger.exception("Could not open the database at %s", settings.db_path)
        return 1

    logger.info("Using SQLite database at %s", settings.db_path)
    bot = Bot(
        settings.token,
        prefixes=list(settings.prefixes),
        log=logger,
        max_age=300,
    )
    register_features(bot, db, logger=logger)

    try:
        bot.run()
    except ConfigurationError as exc:
        logger.error("%s", exc)
        return 2
    except KeyboardInterrupt:
        logger.info("Shutting down.")
    except Exception:
        logger.exception("The bot stopped because of an unexpected error.")
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
