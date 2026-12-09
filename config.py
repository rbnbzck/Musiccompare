"""Zentrale Konfiguration für Discord-Bot und Web-App."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    discord_token: str = os.getenv("DISCORD_TOKEN", "").strip()
    discord_channel_id: int | None = (
        int(os.getenv("DISCORD_CHANNEL_ID").strip())
        if os.getenv("DISCORD_CHANNEL_ID", "").strip().isdigit()
        else None
    )
    discord_bot_filter: tuple[str, ...] = tuple(
        item.strip().lower()
        for item in os.getenv("DISCORD_BOT_FILTER", "").split(",")
        if item.strip()
    )
    tournament_title: str = os.getenv(
        "TOURNAMENT_TITLE", "Discord Musik-KO-Turnier (Top 64)"
    ).strip()
    admin_password: str = os.getenv("ADMIN_PASSWORD", "admin").strip()
    public_url: str = os.getenv("PUBLIC_URL", "http://localhost:8000").strip().rstrip("/")
    host: str = os.getenv("HOST", "0.0.0.0").strip()
    port: int = int(os.getenv("PORT", "8000"))
    database_url: str = os.getenv("DATABASE_URL", "").strip()
    database_path: str = str(
        (BASE_DIR / os.getenv("DATABASE_PATH", "tournament.db")).resolve()
        if not Path(os.getenv("DATABASE_PATH", "tournament.db")).is_absolute()
        else Path(os.getenv("DATABASE_PATH", "tournament.db"))
    )


settings = Settings()
