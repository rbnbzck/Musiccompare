"""Gemeinsamer Starter für Web-App (+ optional Discord-Bot gleichzeitig).

Nutzung:
  python run.py              -> Startet Web-App (und Discord-Bot automatisch, falls DISCORD_TOKEN gesetzt ist)
  python run.py --web-only   -> Startet nur die Web-App
  python run.py --bot-only   -> Startet nur den Discord-Bot
"""

from __future__ import annotations

import argparse
import asyncio
import logging

import uvicorn

from app import app as fastapi_app
from config import settings
from database import Database
from discord_bot import MusicKOBot

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("launcher")


async def run_all(web_only: bool = False, bot_only: bool = False) -> None:
    tasks: list[asyncio.Task] = []

    if not bot_only:
        config = uvicorn.Config(
            fastapi_app,
            host=settings.host,
            port=settings.port,
            log_level="info",
        )
        server = uvicorn.Server(config)
        logger.info("🌐 Web-App startet auf http://localhost:%s (Public: %s)", settings.port, settings.public_url)
        tasks.append(asyncio.create_task(server.serve(), name="web_server"))

    if not web_only:
        if settings.discord_token:
            db = Database()
            bot = MusicKOBot(db)
            logger.info("🤖 Discord-Bot startet...")
            tasks.append(asyncio.create_task(bot.start(settings.discord_token), name="discord_bot"))
        elif bot_only:
            raise SystemExit(
                "FEHLER: DISCORD_TOKEN fehlt in .env! Bitte kopiere .env.example nach .env."
            )
        else:
            logger.warning(
                "ℹ️ DISCORD_TOKEN ist nicht gesetzt — starte nur die Web-App. "
                "Du kannst den Bot jederzeit über .env aktivieren oder im Admin-Tab Demo-Songs testen."
            )

    if not tasks:
        return

    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    for task in pending:
        task.cancel()
    for task in done:
        exc = task.exception()
        if exc:
            raise exc


def main() -> None:
    parser = argparse.ArgumentParser(description="Discord Musik-KO-Turnier Starter")
    parser.add_argument("--web-only", action="store_true", help="Nur die Web-App starten")
    parser.add_argument("--bot-only", action="store_true", help="Nur den Discord-Bot starten")
    args = parser.parse_args()

    try:
        asyncio.run(run_all(web_only=args.web_only, bot_only=args.bot_only))
    except KeyboardInterrupt:
        logger.info("Beendet.")


if __name__ == "__main__":
    main()
