"""KO-Turnier-Validierung, Punkteberechnung, Community-Konsens-Baum & Gesamtsieger-Auswertung."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

ROUND_NAMES_BY_REMAINING = {
    64: "Runde der 64",
    32: "Runde der 32",
    16: "Achtelfinale",
    8: "Viertelfinale",
    4: "Halbfinale",
    2: "Finale",
}


def get_round_name(bracket_size: int, round_idx: int) -> str:
    remaining = bracket_size // (2 ** round_idx)
    return ROUND_NAMES_BY_REMAINING.get(remaining, f"Runde {round_idx + 1}")


def validate_and_clean_picks(
    slots: list[dict[str, Any]], raw_picks: dict[str, Any]
) -> tuple[dict[str, int], int | None, bool]:
    """Validiert Picks eines Teilnehmers entlang des KO-Baums und bereinigt veraltete Folge-Picks.

    Returns: (clean_picks, winner_song_id, is_completed)
    """
    size = len(slots)
    if size < 2 or (size & (size - 1)) != 0:
        return {}, None, False

    total_rounds = int(math.log2(size))
    clean: dict[str, int] = {}

    for r in range(total_rounds):
        matches_in_round = size // (2 ** (r + 1))
        for m in range(matches_in_round):
            match_key = f"r{r}-m{m}"
            if r == 0:
                comp_a = slots[2 * m]["id"]
                comp_b = slots[2 * m + 1]["id"]
            else:
                comp_a = clean.get(f"r{r - 1}-m{2 * m}")
                comp_b = clean.get(f"r{r - 1}-m{2 * m + 1}")

            if comp_a is None or comp_b is None:
                continue

            chosen = raw_picks.get(match_key)
            try:
                chosen_int = int(chosen) if chosen is not None else None
            except (TypeError, ValueError):
                chosen_int = None

            if chosen_int in (comp_a, comp_b):
                clean[match_key] = chosen_int

    final_key = f"r{total_rounds - 1}-m0"
    winner_song_id = clean.get(final_key)
    is_completed = len(clean) == (size - 1) and winner_song_id is not None
    return clean, winner_song_id, is_completed


def evaluate_tournament(
    slots: list[dict[str, Any]], participants: list[dict[str, Any]]
) -> dict[str, Any]:
    """Berechnet Gesamtsieger, Top-64-Rangliste, Community-Konsens-Baum und Teilnehmer-Übersicht."""
    size = len(slots)
    completed = [p for p in participants if p.get("is_completed")]
    total_participants = len(participants)
    completed_count = len(completed)

    if size < 2 or (size & (size - 1)) != 0:
        return {
            "bracket_size": size,
            "total_rounds": 0,
            "total_participants": total_participants,
            "completed_participants": completed_count,
            "overall_winner": None,
            "consensus_winner": None,
            "leaderboard": [],
            "consensus_bracket": [],
            "participant_winners": [],
        }

    total_rounds = int(math.log2(size))
    songs_by_id = {s["id"]: s for s in slots}

    stats: dict[int, dict[str, Any]] = {}
    for s in slots:
        stats[s["id"]] = {
            "song": s,
            "points": 0,
            "champion_votes": 0,
            "final_appearances": 0,
            "semifinal_appearances": 0,
            "match_wins": 0,
            "match_losses": 0,
            "round_reach_sum": 0,
        }

    # Paarweise direkte Duelle: h2h[(winner_id, loser_id)] = count
    h2h: dict[tuple[int, int], int] = defaultdict(int)
    # Match-spezifische Stimmen pro Slot: match_votes[match_key][song_id] = count
    match_votes: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))

    participant_winners: list[dict[str, Any]] = []

    for p in completed:
        clean_picks, winner_id, is_done = validate_and_clean_picks(slots, p.get("picks") or {})
        if not is_done or winner_id is None:
            continue

        # Bestimme höchste erreichte Runde pro Song für diesen Teilnehmer
        furthest_round: dict[int, int] = {s["id"]: 0 for s in slots}

        for r in range(total_rounds):
            matches_in_round = size // (2 ** (r + 1))
            round_pts = 2 ** r  # R64=1, R32=2, AF=4, VF=8, HF=16, Finale=32
            for m in range(matches_in_round):
                key = f"r{r}-m{m}"
                if r == 0:
                    comp_a = slots[2 * m]["id"]
                    comp_b = slots[2 * m + 1]["id"]
                else:
                    comp_a = clean_picks.get(f"r{r - 1}-m{2 * m}")
                    comp_b = clean_picks.get(f"r{r - 1}-m{2 * m + 1}")

                w = clean_picks.get(key)
                if w is None or comp_a is None or comp_b is None:
                    continue
                loser = comp_b if w == comp_a else comp_a

                stats[w]["points"] += round_pts
                stats[w]["match_wins"] += 1
                stats[loser]["match_losses"] += 1
                furthest_round[w] = r + 1

                h2h[(w, loser)] += 1
                match_votes[key][w] += 1

                if total_rounds >= 2 and r == total_rounds - 2:
                    stats[w]["final_appearances"] += 1
                if total_rounds >= 3 and r == total_rounds - 3:
                    stats[w]["semifinal_appearances"] += 1

        stats[winner_id]["champion_votes"] += 1
        for sid, reached in furthest_round.items():
            stats[sid]["round_reach_sum"] += reached

        win_song = songs_by_id.get(winner_id)
        participant_winners.append(
            {
                "participant_id": p["id"],
                "username": p["username"],
                "completed_at": p.get("completed_at"),
                "winner_song": win_song,
            }
        )

    # Rangliste berechnen
    leaderboard: list[dict[str, Any]] = []
    max_possible_per_voter = (2 ** total_rounds) - 1  # 63 bei 64er-Baum
    max_total_points = max_possible_per_voter * completed_count if completed_count > 0 else 1

    for sid, st in stats.items():
        total_matches = st["match_wins"] + st["match_losses"]
        win_rate = round((st["match_wins"] / total_matches) * 100, 1) if total_matches > 0 else 0.0
        avg_round = round(st["round_reach_sum"] / completed_count, 2) if completed_count > 0 else 0.0
        score_pct = round((st["points"] / max_total_points) * 100, 1) if completed_count > 0 else 0.0
        leaderboard.append(
            {
                "song": st["song"],
                "points": st["points"],
                "score_pct": score_pct,
                "champion_votes": st["champion_votes"],
                "final_appearances": st["final_appearances"],
                "semifinal_appearances": st["semifinal_appearances"],
                "match_wins": st["match_wins"],
                "match_losses": st["match_losses"],
                "win_rate": win_rate,
                "avg_round_wins": avg_round,
            }
        )

    leaderboard.sort(
        key=lambda x: (
            -x["points"],
            -x["champion_votes"],
            -x["win_rate"],
            -x["match_wins"],
            x["song"]["seed"],
        )
    )
    for rank, entry in enumerate(leaderboard, start=1):
        entry["rank"] = rank

    # Community-Konsens-Baum simulieren
    stats_lookup = {entry["song"]["id"]: entry for entry in leaderboard}
    consensus_rounds: list[dict[str, Any]] = []
    consensus_picks: dict[str, int] = {}

    if completed_count > 0:
        for r in range(total_rounds):
            matches_in_round = size // (2 ** (r + 1))
            round_matches: list[dict[str, Any]] = []
            for m in range(matches_in_round):
                key = f"r{r}-m{m}"
                if r == 0:
                    comp_a = slots[2 * m]["id"]
                    comp_b = slots[2 * m + 1]["id"]
                else:
                    comp_a = consensus_picks[f"r{r - 1}-m{2 * m}"]
                    comp_b = consensus_picks[f"r{r - 1}-m{2 * m + 1}"]

                # Direkte H2H-Stimmen zwischen comp_a und comp_b
                direct_a = h2h.get((comp_a, comp_b), 0)
                direct_b = h2h.get((comp_b, comp_a), 0)

                entry_a = stats_lookup[comp_a]
                entry_b = stats_lookup[comp_b]

                key_a = (
                    direct_a,
                    entry_a["points"],
                    entry_a["champion_votes"],
                    entry_a["win_rate"],
                    -entry_a["song"]["seed"],
                )
                key_b = (
                    direct_b,
                    entry_b["points"],
                    entry_b["champion_votes"],
                    entry_b["win_rate"],
                    -entry_b["song"]["seed"],
                )
                winner_id = comp_a if key_a >= key_b else comp_b
                consensus_picks[key] = winner_id

                round_matches.append(
                    {
                        "match_id": key,
                        "round_idx": r,
                        "match_idx": m,
                        "song_a": songs_by_id[comp_a],
                        "song_b": songs_by_id[comp_b],
                        "votes_a": direct_a,
                        "votes_b": direct_b,
                        "points_a": entry_a["points"],
                        "points_b": entry_b["points"],
                        "winner_id": winner_id,
                    }
                )
            consensus_rounds.append(
                {
                    "round_idx": r,
                    "name": get_round_name(size, r),
                    "matches": round_matches,
                }
            )

    overall_winner = leaderboard[0] if (completed_count > 0 and leaderboard) else None
    consensus_winner_id = consensus_picks.get(f"r{total_rounds - 1}-m0")
    consensus_winner = stats_lookup.get(consensus_winner_id) if consensus_winner_id else None

    return {
        "bracket_size": size,
        "total_rounds": total_rounds,
        "total_participants": total_participants,
        "completed_participants": completed_count,
        "overall_winner": overall_winner,
        "consensus_winner": consensus_winner,
        "leaderboard": leaderboard,
        "consensus_bracket": consensus_rounds,
        "consensus_picks": consensus_picks,
        "participant_winners": participant_winners,
    }


def format_results_markdown(title: str, results: dict[str, Any]) -> str:
    """Erstellt eine fertige Discord-Markdown-Zusammenfassung für die Siegerehrung."""
    completed = results["completed_participants"]
    winner = results["overall_winner"]
    if not winner or completed == 0:
        return f"**{title}**\nNoch keine abgeschlossenen Turnierbäume vorhanden."

    ws = winner["song"]
    w_label = f"{ws['artist']} – {ws['title']}" if ws["artist"] else ws["title"]

    lines = [
        f"🏆 **{title} — Endergebnis** 🏆",
        f"Ausgewertete Teilnehmer: **{completed}**",
        "",
        f"🥇 **GESAMTSIEGER:** **{w_label}**",
        f"• **{winner['points']} Punkte** ({winner['score_pct']}%) | 👑 {winner['champion_votes']}x Platz 1 | 🎯 {winner['win_rate']}% Duell-Siegquote",
    ]
    if ws.get("url"):
        lines.append(f"• Anhören: {ws['url']}")

    lines.append("")
    lines.append("📊 **Top 10 Gesamtrangliste:**")
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    for entry in results["leaderboard"][:10]:
        s = entry["song"]
        label = f"{s['artist']} – {s['title']}" if s["artist"] else s["title"]
        prefix = medals.get(entry["rank"], f"**#{entry['rank']}**")
        lines.append(
            f"{prefix} {label} — **{entry['points']} Pkt.** (👑 {entry['champion_votes']}x | {entry['win_rate']}%)"
        )

    return "\n".join(lines)
