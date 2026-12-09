"""Parser für Discord-Musikbot-Nachrichten, Embeds und Song-Links.

Unterstützt u.a. Jockie Music, FredBoat, Hydra, Chip, Green-bot, Lara, Pancake,
Soul Music, Uzox, ProBot, eigene Musikbots sowie direkte User-Commands (!play, /play).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

# URL-Muster für Musikplattformen
YOUTUBE_REGEX = re.compile(
    r"(?:https?://)?(?:www\.|m\.|music\.)?"
    r"(?:youtube\.com/(?:watch\?(?:[^\s\"'<>]*&)?v=|shorts/|embed/|live/)|youtu\.be/)"
    r"([A-Za-z0-9_-]{11})",
    re.IGNORECASE,
)

SPOTIFY_TRACK_REGEX = re.compile(
    r"(?:https?://)?open\.spotify\.com/(?:intl-[a-z]{2}/)?track/([A-Za-z0-9]{22})",
    re.IGNORECASE,
)

SOUNDCLOUD_REGEX = re.compile(
    r"(https?://(?:www\.|m\.)?soundcloud\.com/(?!sets/)[A-Za-z0-9_.-]+/(?!sets(?:/|$))[A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)

# URLs, die Playlists, Alben, Künstler oder Kanäle sind (KEINE einzelnen Songs!)
NON_TRACK_URL_REGEX = re.compile(
    r"(?:open\.spotify\.com/(?:intl-[a-z]{2}/)?(?:playlist|album|artist|show|episode|user)/|"
    r"(?:www\.|m\.|music\.)?youtube\.com/(?:playlist\?|channel/|@|c/)|"
    r"soundcloud\.com/[A-Za-z0-9_.-]+/sets/)",
    re.IGNORECASE,
)

MARKDOWN_LINK_REGEX = re.compile(r"\[([^\]]{2,200})\]\((https?://[^)\s]+)\)")
PLAIN_URL_REGEX = re.compile(r"(https?://[^\s<>)\"']+)")

# User-Command-Präfixe zum Abspielen
PLAY_COMMAND_REGEX = re.compile(
    r"^(?:[!?.>;/-]|m!|j!|f!)?(?:play|p|playnext|pn|playtop|pt|search|queue|q)\s+(.+)$",
    re.IGNORECASE,
)

# Typische Status-/Fehlermeldungen von Musikbots, die KEINE Songs sind
IGNORED_PHRASES = (
    "queue is empty",
    "nothing is playing",
    "nothing playing",
    "no track",
    "no results",
    "disconnected",
    "left the voice",
    "left the channel",
    "joined the voice",
    "not in a voice",
    "same voice channel",
    "must be in a voice",
    "voice channel",
    "thank you for using",
    "thanks for using",
    "our service",
    "our services",
    "support server",
    "patreon",
    "vote for",
    "missing permission",
    "cannot join",
    "something went wrong",
    "unable to",
    "failed to",
    "volume set",
    "paused the",
    "resumed the",
    "skipped",
    "cleared the queue",
    "shuffled",
    "loop enabled",
    "loop disabled",
    "autoplay",
    "inactivity",
    "warteschlange ist leer",
    "nichts wird abgespielt",
    "übersprungen",
    "pausiert",
    "fortgesetzt",
    "lautstärke",
    "playlist loaded",
    "loaded playlist",
    "playlist added",
    "added playlist",
    "from playlist",
    "tracks added",
    "tracks from",
    "songs added",
    "songs from",
    "entries added",
    "enqueued playlist",
)

# Typische Bot-Header, die keine Songtitel sind (der eigentliche Titel steht dann in description/fields)
HEADER_LABELS = (
    "now playing",
    "started playing",
    "currently playing",
    "playing",
    "added to queue",
    "added track",
    "track added",
    "enqueued",
    "queued",
    "song added",
    "next up",
    "up next",
    "wird abgespielt",
    "aktueller song",
    "zur warteschlange hinzugefügt",
    "hinzugefügt",
    "warteschlange",
    "music player",
    "musikbot",
)

# Rauschen in Songtiteln entfernen für sauberes Deduplizieren
NOISE_PATTERNS = [
    re.compile(
        r"[\(\[\{]\s*(?:official\s*)?(?:music\s*)?(?:video|audio|lyric(?:s)?(?:\s*video)?|"
        r"hd|hq|4k|uhd|visualizer|mv|m/v|clip\s*officiel|explicit|clean|remastered(?:\s*\d{4})?|"
        r"radio\s*edit|full\s*(?:song|audio|version)|live(?:\s*at[^)\]}]+)?)\s*[\)\]\}]",
        re.IGNORECASE,
    ),
    re.compile(r"[\(\[\{]\s*prod\.?\s*(?:by)?\s*[^)\]}]+[\)\]\}]", re.IGNORECASE),
    re.compile(r"\s*\|.*$"),
]

MARKDOWN_FORMATTING_REGEX = re.compile(r"[*_~`]+")
DURATION_SUFFIX_REGEX = re.compile(r"\s*[\(\[]?\b\d{1,2}:\d{2}(?::\d{2})?\b[\)\]]?\s*$")
LEADING_NUMBER_REGEX = re.compile(r"^\s*(?:#?\d+[.)]\s+|🎵\s*|🎶\s*|▶️?\s*|🎧\s*|💿\s*)")
REQUESTED_BY_REGEX = re.compile(
    r"\s*(?:requested\s*by|angefordert\s*von|added\s*by|queued\s*by)\b.*$",
    re.IGNORECASE,
)


@dataclass
class ExtractedSong:
    title: str
    artist: str = ""
    url: str = ""
    youtube_id: str = ""
    spotify_id: str = ""
    thumbnail: str = ""
    source_bot: str = ""
    timestamp: float | None = None


@dataclass
class AggregatedSong:
    norm_key: str
    title: str
    artist: str = ""
    play_count: int = 0
    url: str = ""
    youtube_id: str = ""
    spotify_id: str = ""
    thumbnail: str = ""
    source_bots: set[str] = field(default_factory=set)

    def to_dict(self, seed: int | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {
            "norm_key": self.norm_key,
            "title": self.title,
            "artist": self.artist,
            "play_count": self.play_count,
            "url": self.url,
            "youtube_id": self.youtube_id,
            "spotify_id": self.spotify_id,
            "thumbnail": self.thumbnail or (
                f"https://i.ytimg.com/vi/{self.youtube_id}/hqdefault.jpg"
                if self.youtube_id
                else ""
            ),
            "source_bot": ", ".join(sorted(b for b in self.source_bots if b))[:120],
        }
        if seed is not None:
            data["seed"] = seed
        return data


def is_non_track_url(text: str) -> bool:
    """Prüft, ob ein Text eine Playlist-, Album-, Künstler- oder Kanal-URL enthält."""
    return bool(text and NON_TRACK_URL_REGEX.search(text))


def is_valid_song_title(title: str) -> bool:
    """Prüft, ob ein extrahierter Titel wirklich wie ein Songtitel aussieht (keine Zahl, kein Bot-Text)."""
    if not title:
        return False
    cleaned = title.strip()
    if len(cleaned) < 2:
        return False
    # Reine Zahlen (z. B. "19" aus "Added 19 tracks") ablehnen
    if re.fullmatch(r"[\d\s.,:#/+-]+", cleaned):
        return False
    # Muss mindestens einen Buchstaben enthalten
    if not re.search(r"[A-Za-zÄÖÜäöüß]", cleaned):
        return False
    if is_ignored_message(cleaned) or is_header_label(cleaned):
        return False
    return True


def extract_media_ids(text: str) -> tuple[str, str, str]:
    """Extrahiert (youtube_id, spotify_id, canonical_url) aus Text oder URL.
    Playlists/Alben werden ausdrücklich ignoriert.
    """
    if not text:
        return "", "", ""

    # Erst Spotify Track prüfen (bevorzugt, da Musikbots oft Spotify-Links posten)
    sp_match = SPOTIFY_TRACK_REGEX.search(text)
    if sp_match:
        sp_id = sp_match.group(1)
        return "", sp_id, f"https://open.spotify.com/track/{sp_id}"

    yt_match = YOUTUBE_REGEX.search(text)
    if yt_match:
        yt_id = yt_match.group(1)
        return yt_id, "", f"https://www.youtube.com/watch?v={yt_id}"

    if is_non_track_url(text):
        return "", "", ""

    sc_match = SOUNDCLOUD_REGEX.search(text)
    if sc_match:
        return "", "", sc_match.group(1)

    return "", "", ""


def clean_song_text(raw: str) -> str:
    """Bereinigt Markdown, Emojis, Dauer-Angaben und unnötige Zusätze."""
    if not raw:
        return ""
    text = raw.splitlines()[0].strip()
    text = MARKDOWN_FORMATTING_REGEX.sub("", text)
    text = LEADING_NUMBER_REGEX.sub("", text)
    text = REQUESTED_BY_REGEX.sub("", text)
    text = DURATION_SUFFIX_REGEX.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" -–—|•·:")
    return text.strip()


def strip_noise_for_key(text: str) -> str:
    """Entfernt '(Official Video)', '[Lyrics]' etc. für Vergleichsschlüssel."""
    cleaned = text
    for pattern in NOISE_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    cleaned = re.sub(r"\b(?:ft|feat|featuring)\.?\b", "feat", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[^a-z0-9äöüß]+", " ", cleaned.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def split_artist_title(
    raw_title: str, explicit_artist: str = "", prefer_by_split: bool = False
) -> tuple[str, str]:
    """Teilt 'Artist - Song Title' oder 'Song Title by Artist' (Jockie Music) sauber auf."""
    title = clean_song_text(raw_title)
    artist = clean_song_text(explicit_artist)

    # Entferne YouTube-Zusätze auch optisch im angezeigten Titel (behutsam)
    display_title = title
    for pattern in NOISE_PATTERNS:
        display_title = pattern.sub("", display_title).strip()
    if display_title:
        title = display_title

    if artist:
        # Wenn Artist bereits am Anfang vom Titel steht ("Artist - Song"), entfernen
        prefix_match = re.match(
            rf"^{re.escape(artist)}\s*[-–—:]\s*(.+)$", title, flags=re.IGNORECASE
        )
        if prefix_match:
            title = prefix_match.group(1).strip()
        # Oder am Ende ("Song by Artist")
        suffix_match = re.match(
            rf"^(.+?)\s+by\s+{re.escape(artist)}$", title, flags=re.IGNORECASE
        )
        if suffix_match:
            title = suffix_match.group(1).strip()
        return artist, title

    # Jockie Music & ähnliche Bots schreiben "<Titel> by <Künstler>"
    if prefer_by_split and " by " in title:
        left, right = title.rsplit(" by ", 1)
        left, right = left.strip(), right.strip()
        if 1 <= len(left) <= 140 and 1 <= len(right) <= 80:
            return right, left

    # Versuche "Artist - Title" Trennung
    for sep in (" - ", " – ", " — "):
        if sep in title:
            parts = title.split(sep, 1)
            left, right = parts[0].strip(), parts[1].strip()
            if 1 <= len(left) <= 60 and 1 <= len(right) <= 140:
                return left, right

    # Fallback: "<Titel> by <Künstler>" auch bei anderen Bots erkennen (wenn Künstler > 2 Zeichen)
    if " by " in title:
        left, right = title.rsplit(" by ", 1)
        left, right = left.strip(), right.strip()
        if len(left) >= 2 and len(right) >= 3 and right.lower() not in {"me", "you", "us", "side", "night", "day"}:
            return right, left

    return "", title


def is_header_label(text: str) -> bool:
    """Prüft, ob ein Embed-Titel nur eine Status-Überschrift ist ('Now Playing')."""
    lowered = clean_song_text(text).lower()
    if not lowered:
        return True
    return any(lowered == h or lowered.startswith(h + " ") or lowered.endswith(" " + h) for h in HEADER_LABELS)


def is_ignored_message(text: str) -> bool:
    """Erkennt typische Bot-Statusmeldungen ohne Song."""
    lowered = (text or "").lower()
    return any(phrase in lowered for phrase in IGNORED_PHRASES)


def normalize_key(title: str, artist: str, youtube_id: str = "", spotify_id: str = "") -> str:
    """Erzeugt einen stabilen Deduplizierungsschlüssel."""
    combined = strip_noise_for_key(f"{artist} {title}".strip())
    if combined and not combined.startswith("http"):
        return f"txt:{combined}"
    if youtube_id:
        return f"yt:{youtube_id}"
    if spotify_id:
        return f"sp:{spotify_id}"
    return ""


def _parse_single_embed(embed: dict[str, Any], bot_name: str, timestamp: float | None) -> ExtractedSong | None:
    """Parst ein einzelnes Discord-Embed eines Musikbots (nur echte Einzelsongs, keine Playlists/Statusmeldungen)."""
    title = (embed.get("title") or "").strip()
    url = (embed.get("url") or "").strip()
    description = (embed.get("description") or "").strip()
    author_name = (embed.get("author_name") or "").strip()
    thumbnail = (embed.get("thumbnail_url") or "").strip()
    fields = embed.get("fields") or []

    all_text = " ".join(
        [title, url, description, author_name]
        + [f"{f.get('name', '')} {f.get('value', '')}" for f in fields]
    )

    # Playlists / Alben / Künstler-Links sofort verwerfen, sofern kein expliziter Einzel-Track drin steckt
    has_single_track_url = bool(
        SPOTIFY_TRACK_REGEX.search(all_text)
        or YOUTUBE_REGEX.search(all_text)
        or SOUNDCLOUD_REGEX.search(all_text)
    )
    if not has_single_track_url:
        # Keine Einzel-Track-URL -> verhindert Service-Meldungen ("Thank you for using our service!"),
        # Fehlermeldungen ("You are not in a voice channel"), Zahlen ("19") und Playlists!
        return None

    if is_ignored_message(all_text) and is_non_track_url(all_text):
        return None

    prefer_by = "jockie" in (bot_name or "").lower()

    # 1. Suche nach explizitem Artist/Uploader in Embed-Feldern
    explicit_artist = ""
    track_field_value = ""
    for f in fields:
        fname = (f.get("name") or "").strip().lower()
        fval = (f.get("value") or "").strip()
        if any(k in fname for k in ("artist", "author", "uploader", "channel", "künstler", "interpret")):
            if "request" not in fname and "user" not in fname:
                explicit_artist = clean_song_text(re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", fval))
        elif any(k in fname for k in ("track", "song", "titel", "title", "now playing", "playing")):
            if not track_field_value:
                track_field_value = fval

    # 2. Strategie A: Markdown-Link [Song Title](URL) in description, track_field oder title
    for candidate in (description, track_field_value, title):
        if not candidate:
            continue
        md_matches = MARKDOWN_LINK_REGEX.findall(candidate)
        for link_text, link_url in md_matches:
            if is_non_track_url(link_url):
                continue
            yt_id, sp_id, canon_url = extract_media_ids(link_url)
            if yt_id or sp_id or canon_url:
                artist, song_title = split_artist_title(
                    link_text, explicit_artist, prefer_by_split=prefer_by
                )
                if is_valid_song_title(song_title):
                    return ExtractedSong(
                        title=song_title,
                        artist=artist,
                        url=canon_url or link_url,
                        youtube_id=yt_id,
                        spotify_id=sp_id,
                        thumbnail=thumbnail or (
                            f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg" if yt_id else ""
                        ),
                        source_bot=bot_name,
                        timestamp=timestamp,
                    )

    # 3. Strategie B: Embed hat eigenen Titel + Einzel-Track-URL (z. B. FredBoat, Chip, Hydra, custom Bots)
    if title and not is_header_label(title) and not is_non_track_url(url):
        yt_id, sp_id, canon_url = extract_media_ids(url or description or all_text)
        if yt_id or sp_id or canon_url:
            artist, song_title = split_artist_title(
                title, explicit_artist, prefer_by_split=prefer_by
            )
            if is_valid_song_title(song_title):
                return ExtractedSong(
                    title=song_title,
                    artist=artist,
                    url=canon_url or url,
                    youtube_id=yt_id,
                    spotify_id=sp_id,
                    thumbnail=thumbnail or (
                        f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg" if yt_id else ""
                    ),
                    source_bot=bot_name,
                    timestamp=timestamp,
                )

    # 4. Strategie C: Header wie "Now Playing" / "Added to queue" + Einzel-Track-URL im Embed
    header_present = is_header_label(title) or is_header_label(author_name)
    if header_present:
        source_text = track_field_value or description
        if source_text:
            cleaned_desc = re.sub(
                r"^(?:now\s+playing|started\s+playing|playing|added|enqueued|queued|track|song)\s*[:\-–—]?\s*",
                "",
                source_text.splitlines()[0].strip(),
                flags=re.IGNORECASE,
            )
            cleaned_desc = re.sub(
                r"\s+to\s+the\s+queue.*$", "", cleaned_desc, flags=re.IGNORECASE
            )
            cleaned_desc = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned_desc)
            title_without_urls = PLAIN_URL_REGEX.sub("", cleaned_desc).strip()
            yt_id, sp_id, canon_url = extract_media_ids(all_text)
            if yt_id or sp_id or canon_url:
                artist, song_title = split_artist_title(
                    title_without_urls, explicit_artist, prefer_by_split=prefer_by
                )
                if is_valid_song_title(song_title):
                    return ExtractedSong(
                        title=song_title,
                        artist=artist,
                        url=canon_url or url,
                        youtube_id=yt_id,
                        spotify_id=sp_id,
                        thumbnail=thumbnail or (
                            f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg" if yt_id else ""
                        ),
                        source_bot=bot_name,
                        timestamp=timestamp,
                    )

    return None


def extract_songs_from_message_dict(
    msg: dict[str, Any], bot_filter: Iterable[str] = ()
) -> list[ExtractedSong]:
    """Extrahiert Songs aus einem serialisierten Discord-Message-Dict."""
    author_name = (msg.get("author_name") or "").strip()
    author_id = str(msg.get("author_id") or "").strip()
    is_bot = bool(msg.get("author_bot", False))
    content = (msg.get("content") or "").strip()
    embeds = msg.get("embeds") or []
    timestamp = msg.get("timestamp")

    filter_terms = [f.strip().lower() for f in bot_filter if f.strip()]
    if filter_terms:
        matches_filter = any(
            term == author_id or term in author_name.lower() for term in filter_terms
        )
        # Wenn ein Bot-Filter gesetzt ist, nur passende Bots akzeptieren
        if not matches_filter:
            return []

    results: list[ExtractedSong] = []

    # 1. Embeds prüfen (Hauptquelle für Musikbots)
    if is_bot or embeds:
        for embed in embeds:
            song = _parse_single_embed(embed, author_name, timestamp)
            if song:
                results.append(song)

    if results:
        return results

    # 2. Bot-Textnachrichten ohne Embed (nur mit gültiger Einzel-Track-URL, keine Playlists)
    if is_bot and content:
        if is_ignored_message(content):
            return []
        prefer_by = "jockie" in author_name.lower()
        md_matches = MARKDOWN_LINK_REGEX.findall(content)
        for link_text, link_url in md_matches:
            if is_non_track_url(link_url):
                continue
            yt_id, sp_id, canon_url = extract_media_ids(link_url)
            if yt_id or sp_id or canon_url:
                artist, song_title = split_artist_title(link_text, prefer_by_split=prefer_by)
                if is_valid_song_title(song_title):
                    results.append(
                        ExtractedSong(
                            title=song_title,
                            artist=artist,
                            url=canon_url or link_url,
                            youtube_id=yt_id,
                            spotify_id=sp_id,
                            thumbnail=(
                                f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg"
                                if yt_id
                                else ""
                            ),
                            source_bot=author_name,
                            timestamp=timestamp,
                        )
                    )
        if results:
            return results

        # Muster: "Now playing: **Song** https://..." (nur mit gültiger Einzel-Track-URL)
        yt_id, sp_id, canon_url = extract_media_ids(content)
        if yt_id or sp_id or canon_url:
            bot_play_match = re.search(
                r"(?:now\s+playing|started\s+playing|added|enqueued|playing|wird\s+abgespielt)"
                r"\s*[:\-–—]?\s*(.+)",
                content,
                flags=re.IGNORECASE,
            )
            if bot_play_match:
                raw_part = bot_play_match.group(1)
                raw_part = re.sub(r"\s+to\s+the\s+queue.*$", "", raw_part, flags=re.IGNORECASE)
                title_only = PLAIN_URL_REGEX.sub("", raw_part).strip()
                artist, song_title = split_artist_title(title_only, prefer_by_split=prefer_by)
                if is_valid_song_title(song_title):
                    results.append(
                        ExtractedSong(
                            title=song_title,
                            artist=artist,
                            url=canon_url,
                            youtube_id=yt_id,
                            spotify_id=sp_id,
                            thumbnail=(
                                f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg"
                                if yt_id
                                else ""
                            ),
                            source_bot=author_name,
                            timestamp=timestamp,
                        )
                    )
        return results

    # 3. User-Nachrichten mit !play + direktem Einzel-Track-Link (Playlists & reine Suchbegriffe werden ignoriert,
    #    da der Musikbot für jeden tatsächlich gespielten Song selbst ein Embed mit Track-Link postet!)
    if not is_bot and content and not filter_terms:
        if is_non_track_url(content):
            return []
        yt_id, sp_id, canon_url = extract_media_ids(content)
        play_match = PLAY_COMMAND_REGEX.match(content)
        if play_match and (yt_id or sp_id or canon_url):
            arg = play_match.group(1).strip()
            title_clean = PLAIN_URL_REGEX.sub("", arg).strip()
            artist, song_title = split_artist_title(title_clean)
            if not is_valid_song_title(song_title):
                song_title = f"Spotify Track ({sp_id})" if sp_id else f"YouTube Track ({yt_id})"
            results.append(
                ExtractedSong(
                    title=song_title,
                    artist=artist,
                    url=canon_url,
                    youtube_id=yt_id,
                    spotify_id=sp_id,
                    thumbnail=(
                        f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg"
                        if yt_id
                        else ""
                    ),
                    source_bot="User-Command",
                    timestamp=timestamp,
                )
            )

    return results


def discord_message_to_dict(message: Any) -> dict[str, Any]:
    """Wandelt ein discord.Message Objekt in ein simples Dict um."""
    embeds_data = []
    for emb in getattr(message, "embeds", []) or []:
        embeds_data.append(
            {
                "title": getattr(emb, "title", None) or "",
                "url": getattr(emb, "url", None) or "",
                "description": getattr(emb, "description", None) or "",
                "author_name": getattr(getattr(emb, "author", None), "name", None) or "",
                "thumbnail_url": getattr(getattr(emb, "thumbnail", None), "url", None) or "",
                "fields": [
                    {
                        "name": getattr(f, "name", "") or "",
                        "value": getattr(f, "value", "") or "",
                    }
                    for f in (getattr(emb, "fields", []) or [])
                ],
            }
        )

    author = getattr(message, "author", None)
    created_at = getattr(message, "created_at", None)
    ts = created_at.timestamp() if isinstance(created_at, datetime) else None

    return {
        "author_name": getattr(author, "display_name", None)
        or getattr(author, "name", "")
        or "",
        "author_id": str(getattr(author, "id", "") or ""),
        "author_bot": bool(getattr(author, "bot", False)),
        "content": getattr(message, "content", "") or "",
        "embeds": embeds_data,
        "timestamp": ts,
    }


def aggregate_songs(
    extracted: Iterable[ExtractedSong], dedup_window_seconds: float = 20.0
) -> list[AggregatedSong]:
    """Fasst alle erkannten Song-Einträge zusammen, dedupliziert Doppelzählungen
    (z. B. User '!play' + direkte Bot-Antwort) und sortiert nach Häufigkeit absteigend.
    """
    by_key: dict[str, AggregatedSong] = {}
    media_to_key: dict[str, str] = {}
    last_seen_ts: dict[str, float] = {}

    # Chronologisch sortieren, falls Timestamps vorhanden
    items = list(extracted)
    if items and all(i.timestamp is not None for i in items):
        items.sort(key=lambda x: x.timestamp or 0.0)

    for song in items:
        key = normalize_key(song.title, song.artist, song.youtube_id, song.spotify_id)
        if not key:
            continue

        # Prüfe ob die gleiche YouTube/Spotify-ID schon unter einem besseren Text-Key existiert
        media_keys = []
        if song.youtube_id:
            media_keys.append(f"yt:{song.youtube_id}")
        if song.spotify_id:
            media_keys.append(f"sp:{song.spotify_id}")

        target_key = None
        for mk in media_keys:
            if mk in media_to_key:
                target_key = media_to_key[mk]
                break

        if target_key is None and key in by_key:
            target_key = key

        # Falls bisher nur ein Fallback-Titel ("YouTube Track (...)") vorhanden war und jetzt ein echter Titel kommt
        if target_key is not None and target_key.startswith(("yt:", "sp:")) and key.startswith("txt:"):
            if key not in by_key:
                existing = by_key.pop(target_key)
                existing.norm_key = key
                existing.title = song.title
                if song.artist:
                    existing.artist = song.artist
                by_key[key] = existing
                if target_key in last_seen_ts:
                    last_seen_ts[key] = last_seen_ts.pop(target_key)
                for mk in media_keys:
                    media_to_key[mk] = key
                target_key = key

        if target_key is None:
            target_key = key
            by_key[target_key] = AggregatedSong(
                norm_key=target_key,
                title=song.title,
                artist=song.artist,
                play_count=0,
                url=song.url,
                youtube_id=song.youtube_id,
                spotify_id=song.spotify_id,
                thumbnail=song.thumbnail,
                source_bots={song.source_bot} if song.source_bot else set(),
            )

        agg = by_key[target_key]

        # Metadaten anreichern (besseren Titel, Artist, Media-IDs übernehmen)
        if song.artist and not agg.artist:
            agg.artist = song.artist
        if song.title and agg.title.startswith(("YouTube Track (", "Spotify Track (")):
            agg.title = song.title
        if song.youtube_id and not agg.youtube_id:
            agg.youtube_id = song.youtube_id
        if song.spotify_id and not agg.spotify_id:
            agg.spotify_id = song.spotify_id
        if song.url and (not agg.url or (song.youtube_id and "youtube" not in agg.url)):
            agg.url = song.url
        if song.thumbnail and not agg.thumbnail:
            agg.thumbnail = song.thumbnail
        if song.source_bot:
            agg.source_bots.add(song.source_bot)

        for mk in media_keys:
            media_to_key[mk] = target_key

        # Doppelzählung innerhalb eines kurzen Zeitfensters verhindern
        # (z. B. "!play <link>" + sofortige "Added to queue" + "Now playing" Nachricht)
        is_recent_dup = False
        if song.timestamp is not None and target_key in last_seen_ts:
            if abs(song.timestamp - last_seen_ts[target_key]) <= dedup_window_seconds:
                is_recent_dup = True

        if not is_recent_dup:
            agg.play_count += 1
            if song.timestamp is not None:
                last_seen_ts[target_key] = song.timestamp

    ranked = sorted(
        by_key.values(),
        key=lambda s: (-s.play_count, s.artist.lower(), s.title.lower()),
    )
    return ranked


def generate_bracket_seed_order(size: int = 64) -> list[int]:
    """Erzeugt die klassische Turnierbaum-Setzliste für Zweierpotenzen (z. B. 64).

    Garantiert: Seed #1 und #2 können frühestens im Finale aufeinandertreffen,
    Top 4 frühestens im Halbfinale, Top 8 im Viertelfinale usw.
    """
    if size < 2 or (size & (size - 1)) != 0:
        raise ValueError(f"Bracket size must be a power of 2, got {size}")

    seeds = [1, 2]
    current_size = 2
    while current_size < size:
        current_size *= 2
        next_seeds: list[int] = []
        for s in seeds:
            next_seeds.append(s)
            next_seeds.append(current_size + 1 - s)
        seeds = next_seeds
    return seeds


def parse_manual_song_list(raw_text: str) -> list[dict[str, Any]]:
    """Parst eine manuelle Songliste (1 Song pro Zeile: 'Artist - Titel | URL | Plays' oder CSV)."""
    songs: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # Ignoriere typische CSV-Header
        if line.lower().startswith(("title,", "titel,", "artist,", "seed,")):
            continue

        parts = [p.strip() for p in re.split(r"\s*\|\s*|\t", line)]
        if len(parts) == 1 and "," in line and "http" not in line.split(",")[0]:
            csv_parts = [p.strip().strip('"') for p in line.split(",")]
            if len(csv_parts) >= 2:
                parts = csv_parts

        raw_title = parts[0]
        url = ""
        play_count = 1

        for extra in parts[1:]:
            if extra.startswith("http://") or extra.startswith("https://"):
                url = extra
            elif extra.isdigit():
                play_count = max(1, int(extra))

        yt_id, sp_id, canon_url = extract_media_ids(url or raw_title)
        title_clean = PLAIN_URL_REGEX.sub("", raw_title).strip()
        artist, title = split_artist_title(title_clean)
        if not title:
            title = f"Track {len(songs) + 1}"

        songs.append(
            {
                "title": title,
                "artist": artist,
                "play_count": play_count,
                "url": canon_url or url,
                "youtube_id": yt_id,
                "spotify_id": sp_id,
                "thumbnail": (
                    f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg" if yt_id else ""
                ),
                "source_bot": "Manueller Import",
            }
        )
    return songs
