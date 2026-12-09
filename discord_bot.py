"""Discord-Bot zum Auslesen der Musikbot-Lieder & Verwalten des KO-Turniers.

Slash-Commands:
  /scan     - Liest die Channel-Historie aus, zählt alle Songs & speichert die Top 64
  /turnier  - Postet den Einladungslink zur KO-Turnier Web-App
  /status   - Zeigt aktuellen Teilnehmerstand & Top 5 meistgespielte Songs
  /gewinner - Wertet alle abgegebenen KO-Bäume aus & kürt den Gesamtsieger in Discord

Standalone CLI-Modus (einmaliges Auslesen ohne laufenden Bot):
  python discord_bot.py --scan-only --channel-id 123456789 --limit 10000
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import datetime, timezone

import discord
from discord import app_commands

from config import settings
from database import Database
from scoring import evaluate_tournament, format_results_markdown
from song_parser import (
    ExtractedSong,
    aggregate_songs,
    discord_message_to_dict,
    extract_songs_from_message_dict,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("discord_bot")


async def scan_channel_songs(
    channel: discord.abc.Messageable,
    limit: int | None = 10000,
    bot_filter: tuple[str, ...] = (),
    progress_callback=None,
) -> tuple[int, list[dict]]:
    """Liest Nachrichten aus einem Discord-Channel aus und gibt (msg_count, ranked_songs) zurück."""
    extracted: list[ExtractedSong] = []
    scanned_messages = 0

    async for message in channel.history(limit=limit, oldest_first=False):
        scanned_messages += 1
        msg_dict = discord_message_to_dict(message)
        found = extract_songs_from_message_dict(msg_dict, bot_filter=bot_filter)
        if found:
            extracted.extend(found)

        if progress_callback and scanned_messages % 500 == 0:
            await progress_callback(scanned_messages, len(extracted))

    aggregated = aggregate_songs(extracted)
    ranked_dicts = [song.to_dict() for song in aggregated]
    return scanned_messages, ranked_dicts


class MusicKOBot(discord.Client):
    def __init__(self, db: Database) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.guilds = True
        super().__init__(intents=intents)
        self.db = db
        self.tree = app_commands.CommandTree(self)
        self._register_commands()

    async def setup_hook(self) -> None:
        await self.tree.sync()
        logger.info("Slash-Commands erfolgreich synchronisiert.")

    async def on_ready(self) -> None:
        logger.info("Discord-Bot eingeloggt als %s (ID: %s)", self.user, self.user.id if self.user else "?")

    def _register_commands(self) -> None:
        @self.tree.command(
            name="scan",
            description="Liest alle Lieder aus einem Musikbot-Channel aus und lädt die Top 64 ins KO-Turnier",
        )
        @app_commands.describe(
            channel="Der Discord-Channel, in dem der Musikbot die Lieder postet (Standard: aktueller Channel)",
            limit="Maximale Anzahl Nachrichten zum Durchsuchen (Standard: 10000, 0 = alle)",
            bot_filter="Optional: Nur Nachrichten eines bestimmten Bots (Name oder Bot-ID, kommagetrennt)",
            reset_votes="Bestehende Abstimmungen zurücksetzen? (Standard: Ja)",
        )
        @app_commands.default_permissions(manage_guild=True)
        async def cmd_scan(
            interaction: discord.Interaction,
            channel: discord.TextChannel | None = None,
            limit: int = 10000,
            bot_filter: str = "",
            reset_votes: bool = True,
        ) -> None:
            target_channel = channel or interaction.channel
            if not isinstance(target_channel, discord.abc.Messageable):
                await interaction.response.send_message(
                    "Diesen Channel kann ich leider nicht auslesen.", ephemeral=True
                )
                return

            await interaction.response.defer(thinking=True)

            filter_tuple = (
                tuple(x.strip().lower() for x in bot_filter.split(",") if x.strip())
                if bot_filter.strip()
                else settings.discord_bot_filter
            )
            msg_limit = None if limit <= 0 else limit

            async def on_progress(scanned: int, hits: int) -> None:
                try:
                    await interaction.edit_original_response(
                        content=f"🔍 Scanne **#{getattr(target_channel, 'name', 'channel')}**... "
                        f"({scanned:,} Nachrichten geprüft, {hits:,} Song-Treffer gefunden)"
                    )
                except discord.HTTPException:
                    pass

            try:
                scanned_count, ranked_songs = await scan_channel_songs(
                    target_channel,
                    limit=msg_limit,
                    bot_filter=filter_tuple,
                    progress_callback=on_progress,
                )
            except discord.Forbidden:
                await interaction.edit_original_response(
                    content="❌ Keine Berechtigung, den Nachrichtenverlauf dieses Channels zu lesen "
                    "(`Read Message History` + `Message Content Intent` prüfen!)."
                )
                return
            except Exception as exc:
                logger.exception("Fehler beim Scannen")
                await interaction.edit_original_response(content=f"❌ Fehler beim Scannen: `{exc}`")
                return

            if len(ranked_songs) < 2:
                await interaction.edit_original_response(
                    content=f"⚠️ Es wurden nur **{len(ranked_songs)}** Songs in **{scanned_count:,}** Nachrichten gefunden. "
                    "Prüfe, ob `Message Content Intent` im Discord Developer Portal aktiviert ist und ob der richtige Channel gewählt wurde."
                )
                return

            now_str = datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
            scan_info = (
                f"Channel #{getattr(target_channel, 'name', 'unbekannt')} · "
                f"{scanned_count:,} Nachrichten · {len(ranked_songs)} einzigartige Songs ({now_str})"
            )
            summary = self.db.save_scraped_and_top_songs(
                ranked_songs,
                max_songs=64,
                scan_info=scan_info,
                reset_participants=reset_votes,
            )

            embed = discord.Embed(
                title="🎵 Musikbot-Scan abgeschlossen!",
                description=(
                    f"Aus **#{getattr(target_channel, 'name', 'channel')}** wurden **{scanned_count:,}** Nachrichten ausgelesen.\n"
                    f"Insgesamt **{summary['total_scraped']}** einzigartige Lieder gefunden → "
                    f"**Top {summary['bracket_size']}** ins KO-Turnier geladen!"
                ),
                color=discord.Color.from_rgb(88, 101, 242),
            )

            top10_lines = []
            for idx, song in enumerate(ranked_songs[:10], start=1):
                label = f"{song['artist']} – {song['title']}" if song["artist"] else song["title"]
                top10_lines.append(f"**#{idx}** {label} (`{song['play_count']}x`)")
            embed.add_field(name="🔥 Top 10 meistgespielte Songs", value="\n".join(top10_lines), inline=False)
            embed.add_field(
                name="🔗 Jetzt mitmachen",
                value=f"Starte das Turnier mit `/turnier` oder direkt unter: {settings.public_url}",
                inline=False,
            )
            await interaction.edit_original_response(content=None, embed=embed)

        @self.tree.command(
            name="turnier",
            description="Postet den Link zum Top-64 Musik-KO-Turnier für alle Mitglieder",
        )
        async def cmd_turnier(interaction: discord.Interaction) -> None:
            cfg = self.db.get_settings()
            songs = self.db.get_songs()
            bracket_size = self.db.get_bracket_size(len(songs))
            participants = self.db.list_participants()
            completed = sum(1 for p in participants if p["is_completed"])

            if bracket_size < 2:
                await interaction.response.send_message(
                    "⚠️ Es sind noch keine Songs im Turnier. Ein Admin kann zuerst `/scan` ausführen!",
                    ephemeral=True,
                )
                return

            embed = discord.Embed(
                title=f"🏆 {cfg.get('tournament_title', settings.tournament_title)}",
                description=(
                    f"Die **Top {bracket_size}** meistgespielten Lieder unseres Musikbots treten im KO-System gegeneinander an!\n\n"
                    f"👉 **Spiele deinen eigenen {bracket_size}er-Turnierbaum durch:**\n"
                    f"**{settings.public_url}**\n\n"
                    "Am Ende werden alle Turnierbäume zusammengerechnet und der ultimative Server-Siegersong gekürt!"
                ),
                color=discord.Color.from_rgb(235, 69, 158),
            )
            embed.add_field(name="🎵 Lieder", value=f"Top {bracket_size}", inline=True)
            embed.add_field(name="👥 Fertige Teilnehmer", value=str(completed), inline=True)
            embed.add_field(
                name="📌 Status",
                value="🟢 Offen" if cfg.get("status") == "open" else "🔴 Beendet",
                inline=True,
            )
            await interaction.response.send_message(embed=embed)

        @self.tree.command(
            name="status",
            description="Zeigt den aktuellen Stand des Musik-KO-Turniers",
        )
        async def cmd_status(interaction: discord.Interaction) -> None:
            cfg = self.db.get_settings()
            songs = self.db.get_songs()
            participants = self.db.list_participants()
            completed = [p for p in participants if p["is_completed"]]
            in_progress = len(participants) - len(completed)

            embed = discord.Embed(
                title=f"📊 Status: {cfg.get('tournament_title', settings.tournament_title)}",
                color=discord.Color.blurple(),
            )
            embed.add_field(name="Geladene Songs", value=str(len(songs)), inline=True)
            embed.add_field(name="Fertige Bäume", value=str(len(completed)), inline=True)
            embed.add_field(name="In Bearbeitung", value=str(in_progress), inline=True)
            if completed:
                names = ", ".join(p["username"] for p in completed[:20])
                if len(completed) > 20:
                    names += f" (+{len(completed) - 20} weitere)"
                embed.add_field(name="✅ Bereits abgestimmt", value=names, inline=False)
            if cfg.get("last_scan_info"):
                embed.set_footer(text=cfg["last_scan_info"])
            await interaction.response.send_message(embed=embed)

        @self.tree.command(
            name="gewinner",
            description="Wertet alle abgeschlossenen KO-Bäume aus und verkündet den Gesamtsieger!",
        )
        @app_commands.describe(turnier_schliessen="Soll das Turnier gleichzeitig für neue Stimmen geschlossen werden?")
        @app_commands.default_permissions(manage_guild=True)
        async def cmd_gewinner(
            interaction: discord.Interaction, turnier_schliessen: bool = False
        ) -> None:
            if turnier_schliessen:
                self.db.set_setting("status", "closed")
                self.db.set_setting("reveal_results", "2")

            cfg = self.db.get_settings()
            slots = self.db.get_seeded_bracket_slots()
            participants = self.db.list_participants(completed_only=True)
            results = evaluate_tournament(slots, participants)

            if not results["overall_winner"]:
                await interaction.response.send_message(
                    "⚠️ Noch kein Mitglied hat den Turnierbaum vollständig abgeschlossen!",
                    ephemeral=True,
                )
                return

            title = cfg.get("tournament_title", settings.tournament_title)
            winner = results["overall_winner"]
            ws = winner["song"]
            w_label = f"{ws['artist']} – {ws['title']}" if ws["artist"] else ws["title"]

            embed = discord.Embed(
                title=f"🏆 GESAMTSIEGER: {w_label}",
                description=format_results_markdown(title, results)[:4000],
                color=discord.Color.gold(),
            )
            if ws.get("thumbnail"):
                embed.set_thumbnail(url=ws["thumbnail"])
            embed.add_field(
                name="🌐 Vollständige Auswertung & Community-Baum",
                value=f"{settings.public_url}#results",
                inline=False,
            )
            await interaction.response.send_message(embed=embed)


async def run_scan_only(channel_id: int, limit: int | None, bot_filter: tuple[str, ...]) -> None:
    """Führt einen einmaligen Scan via CLI durch und beendet sich danach."""
    db = Database()
    intents = discord.Intents.default()
    intents.message_content = True
    intents.guilds = True
    client = discord.Client(intents=intents)

    @client.event
    async def on_ready() -> None:
        try:
            channel = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
            channel_name = getattr(channel, "name", str(channel_id))
            logger.info("Starte Scan in #%s (%s) (Limit: %s)...", channel_name, channel_id, limit or "alle")

            async def cli_progress(scanned_msgs: int, hits: int) -> None:
                logger.info("... %s Nachrichten gescannt, %s Song-Treffer bisher", f"{scanned_msgs:,}", f"{hits:,}")

            scanned, ranked = await scan_channel_songs(
                channel,
                limit=limit,
                bot_filter=bot_filter,
                progress_callback=cli_progress,
            )
            now_str = datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
            info = f"Channel #{channel_name} · {scanned:,} Nachrichten · {len(ranked)} einzigartige Songs ({now_str})"
            summary = db.save_scraped_and_top_songs(
                ranked, max_songs=64, scan_info=info, reset_participants=True
            )
            logger.info(
                "Fertig! %s Nachrichten gescannt, %s einzigartige Songs gefunden, Top %s gespeichert.",
                f"{scanned:,}",
                summary["total_scraped"],
                summary["bracket_size"],
            )
            if ranked:
                logger.info("--- Top 10 meistgespielte Songs ---")
                for idx, s in enumerate(ranked[:10], start=1):
                    label = f"{s['artist']} - {s['title']}" if s["artist"] else s["title"]
                    logger.info("  #%d: %s (%dx)", idx, label, s["play_count"])
        finally:
            await client.close()

    await client.start(settings.discord_token)


def main() -> None:
    parser = argparse.ArgumentParser(description="Discord Musik-KO-Turnier Bot")
    parser.add_argument(
        "--scan-only",
        action="store_true",
        help="Nur einmalig den konfigurierten Channel auslesen und beenden",
    )
    parser.add_argument(
        "--channel-id",
        type=int,
        default=settings.discord_channel_id,
        help="Discord Channel-ID für --scan-only",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10000,
        help="Max. Nachrichten für --scan-only (0 = alle)",
    )
    args = parser.parse_args()

    if not settings.discord_token:
        raise SystemExit(
            "FEHLER: DISCORD_TOKEN ist nicht gesetzt. Bitte kopiere .env.example nach .env und trage deinen Bot-Token ein."
        )

    if args.scan_only:
        if not args.channel_id:
            raise SystemExit("FEHLER: Bitte --channel-id angeben oder DISCORD_CHANNEL_ID in .env setzen.")
        asyncio.run(
            run_scan_only(
                args.channel_id,
                None if args.limit <= 0 else args.limit,
                settings.discord_bot_filter,
            )
        )
    else:
        db = Database()
        bot = MusicKOBot(db)
        bot.run(settings.discord_token)


if __name__ == "__main__":
    main()
