"""FastAPI Web-Server für das Discord Musik-KO-Turnier (Top 64)."""

from __future__ import annotations

from pathlib import Path
import re
import time
import unicodedata
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config import settings
from database import Database
from demo_songs import get_demo_songs
from scoring import (
    DEFAULT_SCORING_MODE,
    SCORING_MODES,
    SKIP_PICK,
    analyze_participant_picks,
    evaluate_tournament,
    format_results_markdown,
    get_round_name,
    get_round_points,
    get_skip_allowed_round,
    normalize_scoring_mode,
    validate_and_clean_picks,
)
from song_parser import parse_manual_song_list

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


# --- Pydantic Schemas (Top-Level für FastAPI Type-Resolution) ---
class JoinRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=40)
    edit_token: str | None = None


class SavePicksRequest(BaseModel):
    edit_token: str
    picks: dict[str, int] = Field(default_factory=dict)


class AdminSettingsRequest(BaseModel):
    tournament_title: str | None = None
    status: str | None = None  # 'open' | 'closed'
    reveal_results: str | None = None  # '0' | '1' | '2'
    scoring_mode: str | None = None  # 'gentle' | 'balanced10' | 'linear' | 'exponential'
    draw_mode: str | None = None  # 'random' | 'seeded'


class AdminReshuffleRequest(BaseModel):
    reset_participants: bool = True


class AdminManualImportRequest(BaseModel):
    raw_text: str
    reset_participants: bool = True


class AdminSongUpdateRequest(BaseModel):
    title: str | None = None
    artist: str | None = None
    play_count: int | None = None
    url: str | None = None
    thumbnail: str | None = None


class AdminDemoRequest(BaseModel):
    reset_participants: bool = True


class AdminJsonImportRequest(BaseModel):
    songs: list[dict[str, Any]]
    scan_info: str = ""
    reset_participants: bool = True
    draw_mode: str | None = None
    bracket_draw_seed: str | None = None


def create_app(db_path: str | None = None, database_url: str | None = None) -> FastAPI:
    app = FastAPI(title="Discord Musik-KO-Turnier", version="1.0.0")
    db = Database(db_path=db_path, database_url=database_url)
    preview_cache: dict[str, tuple[float, dict[str, str]]] = {}

    def _norm_words(text: str) -> set[str]:
        cleaned = unicodedata.normalize("NFKD", text or "")
        cleaned = "".join(ch for ch in cleaned if not unicodedata.combining(ch))
        cleaned = re.sub(r"[\(\[][^)\]]*[\)\]]", " ", cleaned)
        cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()
        return {w for w in cleaned.split() if len(w) >= 2}

    def _preview_matches(
        song_artist: str, song_title: str, cand_artist: str, cand_title: str
    ) -> bool:
        """Verhindert Verwechslungen wie 'Watershed - Indigo Girl' vs. 'Indigo Girls - Watershed'."""
        sa_words = _norm_words(song_artist)
        st_words = _norm_words(song_title)
        ca_words = _norm_words(cand_artist)
        ct_words = _norm_words(cand_title)

        if st_words:
            title_overlap = len(st_words & ct_words) / len(st_words)
            if title_overlap < 0.5:
                return False
        if sa_words:
            artist_overlap = len(sa_words & ca_words) / len(sa_words)
            if artist_overlap < 0.5:
                return False
        return True

    def _lookup_audio_preview(song: dict[str, Any], force_refresh: bool = False) -> dict[str, str]:
        cache_key = f"{song.get('id')}:{song.get('artist')}:{song.get('title')}:{song.get('url')}"
        now = time.time()
        cached = preview_cache.get(cache_key)
        # Max. 5 Min. Cache, da Deezer-Preview-Signaturen (hdnea) nach ~15 Min. ablaufen
        if not force_refresh and cached and (now - cached[0]) < 300:
            return cached[1]

        song_artist = (song.get("artist") or "").strip()
        song_title = (song.get("title") or "").strip()
        deezer_url = ""
        itunes_url = ""
        cover_url = song.get("thumbnail") or ""
        try:
            with httpx.Client(timeout=6.0) as client:
                # 1. Direkt per Deezer-Track-ID, falls URL von Deezer stammt
                dz_match = re.search(r"deezer\.com/(?:[a-z]{2}/)?track/(\d+)", song.get("url") or "", re.I)
                if dz_match:
                    resp = client.get(f"https://api.deezer.com/track/{dz_match.group(1)}")
                    if resp.status_code == 200:
                        data = resp.json()
                        if data.get("preview"):
                            deezer_url = data["preview"]
                            cover_url = (data.get("album") or {}).get("cover_medium") or cover_url

                # 2. Suche über Deezer Public API (mit Artist+Titel-Prüfung gegen Verwechslungen)
                query = f"{song_artist} {song_title}".strip()
                if not deezer_url and query:
                    resp = client.get("https://api.deezer.com/search", params={"q": query, "limit": 5})
                    if resp.status_code == 200:
                        for item in resp.json().get("data") or []:
                            if not item.get("preview"):
                                continue
                            cand_artist = (item.get("artist") or {}).get("name") or ""
                            cand_title = item.get("title") or ""
                            if _preview_matches(song_artist, song_title, cand_artist, cand_title):
                                deezer_url = item["preview"]
                                cover_url = (item.get("album") or {}).get("cover_medium") or cover_url
                                break

                # 3. Zusätzlich iTunes Public Search API (läuft nie ab -> Backup, ebenfalls mit strenger Prüfung!)
                if query:
                    resp = client.get(
                        "https://itunes.apple.com/search",
                        params={"term": query, "media": "music", "country": "DE", "limit": 5},
                    )
                    if resp.status_code == 200:
                        for item in resp.json().get("results") or []:
                            if not item.get("previewUrl"):
                                continue
                            cand_artist = item.get("artistName") or ""
                            cand_title = item.get("trackName") or ""
                            if _preview_matches(song_artist, song_title, cand_artist, cand_title):
                                itunes_url = item["previewUrl"]
                                art = item.get("artworkUrl100") or ""
                                if art and not cover_url:
                                    cover_url = art.replace("100x100bb", "300x300bb")
                                break
        except Exception:
            pass

        primary = deezer_url or itunes_url
        fallback = itunes_url if (deezer_url and itunes_url) else ""
        result = {
            "preview_url": primary,
            "fallback_preview_url": fallback,
            "cover_url": cover_url,
        }
        # Nur erfolgreiche Treffer cachen (niemals temporäre Rate-Limits / leere Ergebnisse cachen!)
        if primary:
            preview_cache[cache_key] = (now, result)
        return result

    def verify_admin(x_admin_password: str | None) -> None:
        if settings.admin_password and (x_admin_password or "") != settings.admin_password:
            raise HTTPException(status_code=403, detail="Falsches Admin-Passwort.")

    # --- Public Tournament API ---
    @app.api_route("/api/health", methods=["GET", "HEAD"])
    def health_check(request: Request) -> Any:
        if request.method == "HEAD":
            return Response(status_code=200)
        return {"status": "ok"}

    @app.get("/api/tournament")
    def get_tournament() -> dict[str, Any]:
        cfg = db.get_settings()
        songs = db.get_active_songs()
        slots = db.get_seeded_bracket_slots()
        bracket_size = len(slots)
        real_song_count = sum(1 for s in slots if s is not None)
        has_play_in = real_song_count < bracket_size
        participants = db.list_participants()
        completed_count = sum(1 for p in participants if p["is_completed"])

        scoring_mode = normalize_scoring_mode(cfg.get("scoring_mode", DEFAULT_SCORING_MODE))
        rounds_meta = []
        if bracket_size >= 2 and real_song_count >= 2:
            import math

            total_rounds = int(math.log2(bracket_size))
            for r in range(total_rounds):
                slot_matches = bracket_size // (2 ** (r + 1))
                if has_play_in and r == 0:
                    real_matches = sum(
                        1
                        for m in range(slot_matches)
                        if slots[2 * m] is not None and slots[2 * m + 1] is not None
                    )
                    pts = 0
                else:
                    real_matches = slot_matches
                    main_r = (r - 1) if has_play_in else r
                    pts = get_round_points(scoring_mode, main_r)
                rounds_meta.append(
                    {
                        "round_idx": r,
                        "name": get_round_name(bracket_size, r, has_play_in=has_play_in),
                        "match_count": slot_matches,
                        "real_match_count": real_matches,
                        "points_per_win": pts,
                    }
                )

        return {
            "title": cfg.get("tournament_title", settings.tournament_title),
            "status": cfg.get("status", "open"),
            "reveal_results": cfg.get("reveal_results", "1"),
            "scoring_mode": scoring_mode,
            "draw_mode": cfg.get("draw_mode", "random"),
            "bracket_draw_seed": cfg.get("bracket_draw_seed", "2026"),
            "skip_allowed_round": get_skip_allowed_round(bracket_size),
            "last_scan_info": cfg.get("last_scan_info", ""),
            "bracket_size": bracket_size,
            "real_song_count": real_song_count,
            "has_play_in": has_play_in,
            "total_songs_loaded": len(songs),
            "total_matches": max(0, real_song_count - 1),
            "rounds": rounds_meta,
            "slots": slots,
            "songs_by_seed": songs,
            "total_participants": len(participants),
            "completed_participants": completed_count,
            "discord_bot_configured": bool(settings.discord_token),
            "admin_password_required": bool(settings.admin_password),
        }

    @app.get("/api/all-songs")
    def get_all_scraped_songs() -> dict[str, Any]:
        raw = db.get_raw_songs(limit=20000)
        raw.sort(
            key=lambda s: (
                -int(s["play_count"]),
                (s.get("artist") or "").lower(),
                (s.get("title") or "").lower(),
            )
        )
        dq_ids = db.get_disqualified_song_ids()
        active_keys = {
            ((s.get("artist") or "").strip().lower(), (s.get("title") or "").strip().lower())
            for s in db.get_songs()
            if int(s["id"]) not in dq_ids
        }
        dq_keys = {
            ((s.get("artist") or "").strip().lower(), (s.get("title") or "").strip().lower())
            for s in db.get_songs()
            if int(s["id"]) in dq_ids
        }
        items = []
        total_plays = 0
        for rank, s in enumerate(raw, start=1):
            plays = int(s["play_count"])
            total_plays += plays
            pair = ((s.get("artist") or "").strip().lower(), (s.get("title") or "").strip().lower())
            items.append(
                {
                    "rank": rank,
                    "title": s["title"],
                    "artist": s["artist"],
                    "play_count": plays,
                    "url": s["url"],
                    "spotify_id": s["spotify_id"],
                    "youtube_id": s["youtube_id"],
                    "in_tournament": pair in active_keys,
                    "disqualified": pair in dq_keys,
                }
            )
        return {
            "total_songs": len(items),
            "total_plays": total_plays,
            "in_tournament_count": sum(1 for x in items if x["in_tournament"]),
            "scan_info": db.get_settings().get("last_scan_info", ""),
            "songs": items,
        }

    @app.get("/api/songs/{song_id}/preview")
    def get_song_preview(song_id: int, refresh: bool = False) -> dict[str, str]:
        songs = db.get_songs()
        song = next((s for s in songs if s["id"] == song_id), None)
        if not song:
            raise HTTPException(status_code=404, detail="Song nicht gefunden.")
        return _lookup_audio_preview(song, force_refresh=refresh)

    @app.post("/api/participants")
    def join_or_resume_participant(payload: JoinRequest) -> dict[str, Any]:
        cfg = db.get_settings()
        try:
            participant, is_new = db.create_or_get_participant(
                payload.username, edit_token=payload.edit_token
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if is_new and cfg.get("status") != "open":
            db.delete_participant(participant["id"])
            raise HTTPException(
                status_code=403,
                detail="Das Turnier ist bereits beendet. Neue Teilnahmen sind geschlossen.",
            )

        # Wenn der Name bereits existiert, aber kein passender edit_token mitgesendet wurde
        if not is_new and "edit_token" not in participant:
            # Wenn der Baum noch nicht abgeschlossen ist und kein Token mitgeschickt wurde,
            # informieren wir freundlich, dass der Name bereits vergeben ist.
            return {
                "status": "exists_readonly",
                "message": "Dieser Name existiert bereits. Du kannst das Ergebnis ansehen oder einen anderen Namen wählen.",
                "participant": participant,
            }

        return {
            "status": "created" if is_new else "resumed",
            "participant": participant,
            "slots": db.get_slots_for_participant(participant["id"]),
        }

    @app.get("/api/participants/{participant_id}")
    def get_participant_detail(participant_id: str) -> dict[str, Any]:
        participant = db.get_participant(participant_id)
        if not participant:
            raise HTTPException(status_code=404, detail="Teilnehmer nicht gefunden.")
        participant["slots"] = db.get_slots_for_participant(participant_id)
        return participant

    @app.put("/api/participants/{participant_id}/picks")
    def save_picks(participant_id: str, payload: SavePicksRequest) -> dict[str, Any]:
        cfg = db.get_settings()
        if cfg.get("status") != "open":
            raise HTTPException(
                status_code=403, detail="Das Turnier ist geschlossen — Änderungen nicht mehr möglich."
            )

        slots = db.get_slots_for_participant(participant_id)
        if len(slots) < 2:
            raise HTTPException(status_code=400, detail="Es sind noch keine Turnier-Songs geladen.")

        dq_ids = db.get_disqualified_song_ids()
        clean_picks, winner_song_id, is_completed, playable_matches = analyze_participant_picks(
            slots, payload.picks, disqualified_ids=dq_ids
        )
        try:
            updated = db.save_participant_picks(
                participant_id=participant_id,
                edit_token=payload.edit_token,
                picks=clean_picks,
                winner_song_id=winner_song_id,
                is_completed=is_completed,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        return {
            "participant": updated,
            "valid_picks_count": len(clean_picks),
            "total_matches": playable_matches,
            "is_completed": is_completed,
        }

    @app.get("/api/results")
    def get_results(
        participant_id: str | None = None,
        x_admin_password: str | None = Header(default=None),
    ) -> dict[str, Any]:
        cfg = db.get_settings()
        reveal_mode = cfg.get("reveal_results", "1")
        is_admin = bool(
            not settings.admin_password
            or (x_admin_password and x_admin_password == settings.admin_password)
        )

        locked = False
        lock_reason = ""
        if not is_admin:
            if reveal_mode == "0":
                locked = True
                if cfg.get("status") == "closed":
                    lock_reason = (
                        "Das Voting ist beendet! Die Auswertung und das Recap werden "
                        "gleich vom Admin freigeschaltet."
                    )
                else:
                    lock_reason = (
                        "Die Gesamtauswertung bleibt geheim, bis der Admin sie freischaltet."
                    )
            elif reveal_mode == "1" and cfg.get("status") == "open":
                p = db.get_participant(participant_id) if participant_id else None
                if not (p and p.get("is_completed")):
                    locked = True
                    lock_reason = (
                        "Schließe zuerst deinen eigenen KO-Turnierbaum ab, um die "
                        "Gesamtauswertung spoilerfrei zu sehen!"
                    )

        slots = db.get_seeded_bracket_slots()
        participants = db.list_participants()

        if locked:
            return {
                "locked": True,
                "lock_reason": lock_reason,
                "total_participants": len(participants),
                "completed_participants": sum(1 for p in participants if p["is_completed"]),
            }

        scoring_mode = normalize_scoring_mode(cfg.get("scoring_mode", DEFAULT_SCORING_MODE))
        results = evaluate_tournament(
            slots,
            participants,
            scoring_mode=scoring_mode,
            slots_provider=db.get_slots_for_participant,
            disqualified_ids=db.get_disqualified_song_ids(),
        )
        results["locked"] = False
        results["discord_markdown"] = format_results_markdown(
            cfg.get("tournament_title", settings.tournament_title), results
        )
        return results

    # --- Admin API ---
    @app.post("/api/admin/auth")
    def check_admin_auth(x_admin_password: str | None = Header(default=None)) -> dict[str, Any]:
        verify_admin(x_admin_password)
        return {"ok": True}

    @app.get("/api/admin/overview")
    def admin_overview(x_admin_password: str | None = Header(default=None)) -> dict[str, Any]:
        verify_admin(x_admin_password)
        dq_ids = db.get_disqualified_song_ids()
        songs_out = [
            {**s, "disqualified": int(s["id"]) in dq_ids}
            for s in db.get_songs()
        ]
        return {
            "settings": db.get_settings(),
            "songs": songs_out,
            "raw_songs_count": len(db.get_raw_songs(limit=1000)),
            "participants": db.list_participants(),
            "db_backend": db.backend_name,
        }

    @app.get("/api/admin/export-songs")
    def admin_export_songs(x_admin_password: str | None = Header(default=None)) -> dict[str, Any]:
        verify_admin(x_admin_password)
        cfg = db.get_settings()
        songs = db.get_songs()
        return {
            "tournament_title": cfg.get("tournament_title", settings.tournament_title),
            "scan_info": cfg.get("last_scan_info", ""),
            "draw_mode": cfg.get("draw_mode", "random"),
            "bracket_draw_seed": cfg.get("bracket_draw_seed", "2026"),
            "songs": songs,
        }

    @app.post("/api/admin/import-json")
    def admin_import_json(
        payload: AdminJsonImportRequest,
        x_admin_password: str | None = Header(default=None),
    ) -> dict[str, Any]:
        verify_admin(x_admin_password)
        if len(payload.songs) < 2:
            raise HTTPException(
                status_code=400,
                detail="Die JSON-Datei muss mindestens 2 Songs enthalten.",
            )
        cleaned = []
        for idx, s in enumerate(payload.songs):
            cleaned.append(
                {
                    "norm_key": s.get("norm_key") or f"json:{idx}:{s.get('spotify_id') or s.get('youtube_id') or s.get('title', '')}",
                    "title": str(s.get("title", f"Song #{idx + 1}")).strip() or f"Song #{idx + 1}",
                    "artist": str(s.get("artist", "")).strip(),
                    "play_count": max(1, int(s.get("play_count", 1))),
                    "url": str(s.get("url", "")).strip(),
                    "youtube_id": str(s.get("youtube_id", "")).strip(),
                    "spotify_id": str(s.get("spotify_id", "")).strip(),
                    "thumbnail": str(s.get("thumbnail", "")).strip(),
                    "source_bot": str(s.get("source_bot", "JSON-Import")).strip(),
                }
            )
        summary = db.save_scraped_and_top_songs(
            cleaned,
            max_songs=128,
            scan_info=payload.scan_info or f"JSON-Upload ({len(cleaned)} Songs)",
            reset_participants=payload.reset_participants,
            exact_count=True,
        )
        if payload.draw_mode in ("random", "seeded"):
            db.set_setting("draw_mode", payload.draw_mode)
        if payload.bracket_draw_seed:
            db.set_setting("bracket_draw_seed", str(payload.bracket_draw_seed))
        return summary

    @app.put("/api/admin/settings")
    def update_admin_settings(
        payload: AdminSettingsRequest,
        x_admin_password: str | None = Header(default=None),
    ) -> dict[str, Any]:
        verify_admin(x_admin_password)
        if payload.tournament_title is not None and payload.tournament_title.strip():
            db.set_setting("tournament_title", payload.tournament_title.strip())
        if payload.status in ("open", "closed"):
            db.set_setting("status", payload.status)
        if payload.reveal_results in ("0", "1", "2"):
            db.set_setting("reveal_results", payload.reveal_results)
        if payload.scoring_mode in SCORING_MODES:
            db.set_setting("scoring_mode", payload.scoring_mode)
        if payload.draw_mode in ("random", "seeded"):
            db.set_setting("draw_mode", payload.draw_mode)
        return {"settings": db.get_settings()}

    @app.post("/api/admin/reshuffle")
    def admin_reshuffle(
        payload: AdminReshuffleRequest,
        x_admin_password: str | None = Header(default=None),
    ) -> dict[str, Any]:
        verify_admin(x_admin_password)
        new_seed = db.reshuffle_bracket(reset_participants=payload.reset_participants)
        return {"bracket_draw_seed": new_seed, "reset_participants": payload.reset_participants}

    @app.post("/api/admin/load-demo")
    def admin_load_demo(
        payload: AdminDemoRequest,
        x_admin_password: str | None = Header(default=None),
    ) -> dict[str, Any]:
        verify_admin(x_admin_password)
        demo = get_demo_songs()
        summary = db.save_scraped_and_top_songs(
            demo,
            max_songs=64,
            scan_info="Demo-Datensatz geladen (64 bekannte Songs mit YouTube-Previews)",
            reset_participants=payload.reset_participants,
        )
        return summary

    @app.post("/api/admin/import-manual")
    def admin_import_manual(
        payload: AdminManualImportRequest,
        x_admin_password: str | None = Header(default=None),
    ) -> dict[str, Any]:
        verify_admin(x_admin_password)
        parsed = parse_manual_song_list(payload.raw_text)
        if len(parsed) < 2:
            raise HTTPException(
                status_code=400,
                detail="Bitte mindestens 2 Songs eingeben (ideal: 64 Zeilen für ein 64er-Turnier).",
            )
        parsed.sort(key=lambda s: -s["play_count"])
        summary = db.save_scraped_and_top_songs(
            parsed,
            max_songs=128,
            scan_info=f"Manueller Import ({len(parsed)} Songs)",
            reset_participants=payload.reset_participants,
            exact_count=True,
        )
        return summary

    @app.put("/api/admin/songs/{song_id}")
    def admin_update_song(
        song_id: int,
        payload: AdminSongUpdateRequest,
        x_admin_password: str | None = Header(default=None),
    ) -> dict[str, Any]:
        verify_admin(x_admin_password)
        updated = db.update_song(song_id, payload.model_dump())
        if not updated:
            raise HTTPException(status_code=404, detail="Song nicht gefunden.")
        return updated

    @app.delete("/api/admin/participants/{participant_id}")
    def admin_delete_participant(
        participant_id: str,
        x_admin_password: str | None = Header(default=None),
    ) -> dict[str, Any]:
        verify_admin(x_admin_password)
        ok = db.delete_participant(participant_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Teilnehmer nicht gefunden.")
        return {"deleted": True}

    @app.post("/api/admin/reset-participants")
    def admin_reset_participants(
        x_admin_password: str | None = Header(default=None),
    ) -> dict[str, Any]:
        verify_admin(x_admin_password)
        count = db.reset_participants()
        return {"deleted_count": count}

    # --- Static Frontend ---
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def serve_index() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/songs")
    def serve_all_songs() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "songs.html"))

    @app.get("/recap")
    def serve_recap() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "recap.html"))

    return app


app = create_app()
