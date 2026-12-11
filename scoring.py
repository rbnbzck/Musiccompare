"""KO-Turnier-Validierung, Punkteberechnung, Community-Konsens-Baum & Gesamtsieger-Auswertung."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Callable

ROUND_NAMES_BY_REMAINING = {
    128: "Runde der 128",
    64: "Runde der 64",
    32: "Runde der 32",
    16: "Achtelfinale",
    8: "Viertelfinale",
    4: "Halbfinale",
    2: "Finale",
}

DEFAULT_SCORING_MODE = "gentle"
SKIP_PICK = 0  # In Runde der 64: beide Songs 0 Punkte, nächster Gegner erhält Freilos


def get_skip_allowed_round(bracket_size: int) -> int | None:
    """Gibt den Runden-Index der 'Runde der 64' zurück (wo Skip erlaubt ist), oder None."""
    if bracket_size < 64 or (bracket_size & (bracket_size - 1)) != 0:
        return None
    total_rounds = int(math.log2(bracket_size))
    for r in range(total_rounds):
        if bracket_size // (2 ** r) == 64:
            return r
    return None

SCORING_MODES: dict[str, dict[str, str]] = {
    "gentle": {
        "label": "Sanft ansteigend (1 / 3 / 6 / 10 / 15 / 21)",
        "short": "+1/+2/+3/+4/+5/+6 pro Runde",
    },
    "balanced10": {
        "label": "Ausgewogene 10er-Skala (1 / 2 / 4 / 6 / 8 / 10)",
        "short": "10er-Skala",
    },
    "linear": {
        "label": "Linear: 1 Punkt pro Sieg (1 / 2 / 3 / 4 / 5 / 6)",
        "short": "1 Pkt. pro Sieg",
    },
    "exponential": {
        "label": "Klassisch exponentiell (1 / 3 / 7 / 15 / 31 / 63)",
        "short": "×2 pro Runde",
    },
}


def normalize_scoring_mode(mode: str | None) -> str:
    cleaned = (mode or "").strip().lower()
    return cleaned if cleaned in SCORING_MODES else DEFAULT_SCORING_MODE


def get_round_points(scoring_mode: str, round_idx: int) -> int:
    """Gibt die Punkte für einen gewonnenen Sieg in Runde round_idx (0-basiert) zurück."""
    mode = normalize_scoring_mode(scoring_mode)
    if mode == "linear":
        return 1
    if mode == "balanced10":
        # Kumulativ für 6 Runden: 1, 2, 4, 6, 8, 10 -> Zuwachs pro Runde: 1, 1, 2, 2, 2, 2
        increments = (1, 1, 2, 2, 2, 2)
        return increments[round_idx] if round_idx < len(increments) else 2
    if mode == "exponential":
        return 2 ** round_idx
    # Default: "gentle" -> +1, +2, +3, +4, +5, +6 (kumulativ: 1, 3, 6, 10, 15, 21)
    return round_idx + 1


def get_scoring_meta(
    scoring_mode: str, bracket_size: int, has_play_in: bool = False
) -> dict[str, Any]:
    mode = normalize_scoring_mode(scoring_mode)
    # Bei einer Quali-Runde (Freilose in Runde 0) zählen Punkte erst ab dem Hauptturnier (z. B. Runde der 64),
    # damit Freilos-Songs und Quali-Sieger exakt dieselbe Maximalpunktzahl haben!
    main_size = bracket_size // 2 if (has_play_in and bracket_size >= 4) else bracket_size
    total_rounds = (
        int(math.log2(main_size))
        if main_size >= 2 and (main_size & (main_size - 1)) == 0
        else 0
    )
    per_round = [get_round_points(mode, r) for r in range(total_rounds)]
    cumulative: list[int] = []
    running = 0
    for pts in per_round:
        running += pts
        cumulative.append(running)
    round_labels = [get_round_name(main_size, r) for r in range(total_rounds)]
    short_names = {
        "Runde der 128": "R128",
        "Runde der 64": "R64",
        "Runde der 32": "R32",
        "Achtelfinale": "AF",
        "Viertelfinale": "VF",
        "Halbfinale": "HF",
        "Finale": "Finale",
    }
    formula_parts = [
        f"{short_names.get(name, name)}=+{pts}"
        for name, pts in zip(round_labels, per_round)
    ]
    max_pts = sum(per_round)
    quali_hint = " (Quali = Einzug in R64, 0 Bonus-Pkt.)" if has_play_in else ""
    formula_text = (
        f"Punkte pro Sieg: {' · '.join(formula_parts)} (gesamt max. {max_pts} Pkt./Person){quali_hint}"
        if per_round
        else ""
    )
    return {
        "mode": mode,
        "label": SCORING_MODES[mode]["label"],
        "per_round": per_round,
        "cumulative": cumulative,
        "max_per_voter": max_pts,
        "has_play_in": has_play_in,
        "formula_text": formula_text,
    }


def get_round_name(bracket_size: int, round_idx: int, has_play_in: bool = False) -> str:
    if has_play_in and round_idx == 0:
        return "Qualifikation"
    remaining = bracket_size // (2 ** round_idx)
    return ROUND_NAMES_BY_REMAINING.get(remaining, f"Runde {round_idx + 1}")


def _resolve_match_pair(
    slots: list[dict[str, Any] | None],
    resolved_winners: dict[str, int],
    r: int,
    m: int,
) -> tuple[int | None, int | None]:
    if r == 0:
        a = slots[2 * m]
        b = slots[2 * m + 1]
        return (a["id"] if a else None, b["id"] if b else None)
    return (
        resolved_winners.get(f"r{r - 1}-m{2 * m}"),
        resolved_winners.get(f"r{r - 1}-m{2 * m + 1}"),
    )


def analyze_participant_picks(
    slots: list[dict[str, Any] | None],
    raw_picks: dict[str, Any],
    disqualified_ids: set[int] | None = None,
) -> tuple[dict[str, int], int | None, bool, int]:
    """Validiert Picks inkl. Quali-Freilosen, R64-Skip (SKIP_PICK=0), nachträglicher Disqualifikation
    und daraus folgenden R32+-Freilosen.

    Returns: (clean_picks, winner_song_id, is_completed, playable_matches_count)
    """
    size = len(slots)
    if size < 2 or (size & (size - 1)) != 0:
        return {}, None, False, 0

    real_songs = [s for s in slots if s is not None]
    if len(real_songs) < 2:
        return {}, None, False, 0

    dq_ids = disqualified_ids or set()
    total_rounds = int(math.log2(size))
    skip_round = get_skip_allowed_round(size)
    clean: dict[str, int] = {}
    resolved: dict[str, int] = {}
    playable_matches = 0

    for r in range(total_rounds):
        matches_in_round = size // (2 ** (r + 1))
        for m in range(matches_in_round):
            match_key = f"r{r}-m{m}"
            comp_a, comp_b = _resolve_match_pair(slots, resolved, r, m)

            # Beide Slots leer in Runde 0 (falls beide Quali-Songs disqualifiziert wurden)
            if r == 0 and comp_a is None and comp_b is None:
                resolved[match_key] = SKIP_PICK
                continue

            # Freilos (Bye) in Runde 0 (Quali) -> einziger Teilnehmer rückt automatisch weiter
            if r == 0 and (comp_a is None) != (comp_b is None):
                resolved[match_key] = comp_a if comp_a is not None else comp_b  # type: ignore[assignment]
                continue

            if comp_a is None or comp_b is None:
                continue

            # Kaskadierendes Doppel-Skip (beide Vorgänger-Duelle wurden übersprungen)
            if comp_a == SKIP_PICK and comp_b == SKIP_PICK:
                resolved[match_key] = SKIP_PICK
                continue

            # Freilos durch übersprungenes Nachbar-Duell in Runde der 64!
            if (comp_a == SKIP_PICK) != (comp_b == SKIP_PICK):
                resolved[match_key] = comp_a if comp_a > 0 else comp_b
                continue

            # Reguläres, spielbares Duell zwischen zwei echten Songs
            playable_matches += 1
            chosen = raw_picks.get(match_key)
            try:
                chosen_int = int(chosen) if chosen is not None else None
            except (TypeError, ValueError):
                chosen_int = None

            if chosen_int in (comp_a, comp_b):
                clean[match_key] = chosen_int
                resolved[match_key] = chosen_int
            elif skip_round is not None and r == skip_round and chosen_int == SKIP_PICK:
                clean[match_key] = SKIP_PICK
                resolved[match_key] = SKIP_PICK
            elif chosen_int is not None and chosen_int in dq_ids:
                # Bestehender Vote vor nachträglicher Disqualifikation eines Songs:
                # Vote bleibt gültig ohne Reset! In R64 -> Skip (0 Pkt.), sonst weiterrücken des Gegners.
                if skip_round is not None and r == skip_round:
                    clean[match_key] = SKIP_PICK
                    resolved[match_key] = SKIP_PICK
                else:
                    clean[match_key] = comp_a
                    resolved[match_key] = comp_a

    final_key = f"r{total_rounds - 1}-m0"
    final_val = resolved.get(final_key)
    winner_song_id = final_val if (final_val is not None and final_val > 0) else None
    is_completed = (
        playable_matches > 0
        and len(clean) == playable_matches
        and winner_song_id is not None
    )
    return clean, winner_song_id, is_completed, playable_matches


def validate_and_clean_picks(
    slots: list[dict[str, Any] | None],
    raw_picks: dict[str, Any],
    disqualified_ids: set[int] | None = None,
) -> tuple[dict[str, int], int | None, bool]:
    """Validiert Picks eines Teilnehmers entlang des KO-Baums (inkl. Freilose & R64-Skip).

    Returns: (clean_picks, winner_song_id, is_completed)
    """
    clean, winner_song_id, is_completed, _ = analyze_participant_picks(
        slots, raw_picks, disqualified_ids=disqualified_ids
    )
    return clean, winner_song_id, is_completed


def evaluate_tournament(
    slots: list[dict[str, Any] | None],
    participants: list[dict[str, Any]],
    scoring_mode: str = DEFAULT_SCORING_MODE,
    slots_provider: Callable[[str], list[dict[str, Any] | None]] | None = None,
    disqualified_ids: set[int] | None = None,
) -> dict[str, Any]:
    """Berechnet Gesamtsieger, Rangliste, Community-Konsens-Baum, Analysen & Teilnehmer-Übersicht.
    Unterstützt sowohl gemeinsame Turnierbäume als auch individuelle Zufalls-Bäume pro Mitglied
    (über slots_provider(participant_id)).
    """
    size = len(slots)
    real_songs = [s for s in slots if s is not None]
    has_play_in = len(real_songs) < size
    mode = normalize_scoring_mode(scoring_mode)
    scoring_meta = get_scoring_meta(mode, size, has_play_in=has_play_in)
    completed = [p for p in participants if p.get("is_completed")]
    total_participants = len(participants)
    completed_count = len(completed)

    if size < 2 or (size & (size - 1)) != 0 or len(real_songs) < 2:
        return {
            "bracket_size": size,
            "real_song_count": len(real_songs),
            "has_play_in": has_play_in,
            "total_rounds": 0,
            "total_participants": total_participants,
            "completed_participants": completed_count,
            "scoring": scoring_meta,
            "overall_winner": None,
            "consensus_winner": None,
            "leaderboard": [],
            "consensus_bracket": [],
            "participant_winners": [],
            "analytics": {},
        }

    total_rounds = int(math.log2(size))
    songs_by_id = {s["id"]: s for s in real_songs}

    stats: dict[int, dict[str, Any]] = {}
    for s in real_songs:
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

    h2h: dict[tuple[int, int], int] = defaultdict(int)
    match_votes: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    song_round_history: dict[int, list[int]] = {s["id"]: [] for s in real_songs}
    valid_participants: list[tuple[dict[str, Any], dict[int, int]]] = []
    total_decisions = 0
    upset_decisions = 0
    skipped_decisions = 0

    participant_winners: list[dict[str, Any]] = []

    for p in completed:
        p_slots = slots_provider(p["id"]) if slots_provider else slots
        clean_picks, winner_id, is_done = validate_and_clean_picks(
            p_slots, p.get("picks") or {}, disqualified_ids=disqualified_ids
        )
        if not is_done or winner_id is None:
            continue

        furthest_round: dict[int, int] = {s["id"]: 0 for s in real_songs}
        voter_points: dict[int, int] = {s["id"]: 0 for s in real_songs}
        resolved: dict[str, int] = {}

        for r in range(total_rounds):
            matches_in_round = size // (2 ** (r + 1))
            # Quali-Runde gibt 0 Bonus-Punkte, Hauptturnier startet bei R64 = +1 usw.
            if has_play_in and r == 0:
                round_pts = 0
            else:
                main_r = (r - 1) if has_play_in else r
                round_pts = get_round_points(mode, main_r)

            for m in range(matches_in_round):
                key = f"r{r}-m{m}"
                comp_a, comp_b = _resolve_match_pair(p_slots, resolved, r, m)

                # Beide Slots leer in Runde 0 (beide Quali-Songs disqualifiziert)
                if r == 0 and comp_a is None and comp_b is None:
                    resolved[key] = SKIP_PICK
                    continue

                # Automatisches Freilos in Runde 0 (Quali)
                if r == 0 and (comp_a is None) != (comp_b is None):
                    bye_winner = comp_a if comp_a is not None else comp_b
                    assert bye_winner is not None
                    resolved[key] = bye_winner
                    furthest_round[bye_winner] = max(furthest_round[bye_winner], 1)
                    continue

                if comp_a is None or comp_b is None:
                    continue

                # Doppel-Skip-Kaskade -> leerer Ast
                if comp_a == SKIP_PICK and comp_b == SKIP_PICK:
                    resolved[key] = SKIP_PICK
                    continue

                # Freilos durch Skip des vorherigen Gegners -> Song rückt automatisch weiter & erhält Rundenpunkte!
                if (comp_a == SKIP_PICK) != (comp_b == SKIP_PICK):
                    bye_winner = comp_a if comp_a > 0 else comp_b
                    resolved[key] = bye_winner
                    stats[bye_winner]["points"] += round_pts
                    voter_points[bye_winner] += round_pts
                    furthest_round[bye_winner] = r + 1
                    if total_rounds >= 2 and r == total_rounds - 2:
                        stats[bye_winner]["final_appearances"] += 1
                    if total_rounds >= 3 and r == total_rounds - 3:
                        stats[bye_winner]["semifinal_appearances"] += 1
                    continue

                w = clean_picks.get(key)
                if w is None:
                    continue
                if w == SKIP_PICK:
                    # Beide Songs übersprungen -> 0 Punkte für beide!
                    resolved[key] = SKIP_PICK
                    skipped_decisions += 1
                    continue

                resolved[key] = w
                loser = comp_b if w == comp_a else comp_a

                total_decisions += 1
                if songs_by_id[w]["seed"] > songs_by_id[loser]["seed"]:
                    upset_decisions += 1

                stats[w]["points"] += round_pts
                voter_points[w] += round_pts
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
            song_round_history[sid].append(reached)

        valid_participants.append((p, voter_points))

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
    max_possible_per_voter = scoring_meta["max_per_voter"] or 1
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

    # Community-Konsens-Baum simulieren (inkl. Freilose)
    stats_lookup = {entry["song"]["id"]: entry for entry in leaderboard}
    consensus_rounds: list[dict[str, Any]] = []
    consensus_picks: dict[str, int] = {}
    consensus_resolved: dict[str, int] = {}

    if completed_count > 0:
        for r in range(total_rounds):
            matches_in_round = size // (2 ** (r + 1))
            round_matches: list[dict[str, Any]] = []
            for m in range(matches_in_round):
                key = f"r{r}-m{m}"
                comp_a, comp_b = _resolve_match_pair(slots, consensus_resolved, r, m)

                # Freilos in Runde 0 -> automatisch weiter, nicht als Duell zählen
                if r == 0 and (comp_a is None) != (comp_b is None):
                    bye_w = comp_a if comp_a is not None else comp_b
                    assert bye_w is not None
                    consensus_resolved[key] = bye_w
                    continue

                if comp_a is None or comp_b is None:
                    continue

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
                consensus_resolved[key] = winner_id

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
                    "name": get_round_name(size, r, has_play_in=has_play_in),
                    "matches": round_matches,
                }
            )

    overall_winner = leaderboard[0] if (completed_count > 0 and leaderboard) else None
    consensus_winner_id = consensus_resolved.get(f"r{total_rounds - 1}-m0")
    consensus_winner = stats_lookup.get(consensus_winner_id) if consensus_winner_id else None

    # --- Erweiterte Auswertungs-Analysen ---
    analytics = _compute_analytics(
        leaderboard=leaderboard,
        consensus_rounds=consensus_rounds,
        consensus_picks=consensus_picks,
        song_round_history=song_round_history,
        valid_participants=valid_participants,
        total_decisions=total_decisions,
        upset_decisions=upset_decisions,
        skipped_decisions=skipped_decisions,
        total_rounds=total_rounds,
    )

    return {
        "bracket_size": size,
        "real_song_count": len(real_songs),
        "has_play_in": has_play_in,
        "total_rounds": total_rounds,
        "total_participants": total_participants,
        "completed_participants": completed_count,
        "scoring": scoring_meta,
        "overall_winner": overall_winner,
        "consensus_winner": consensus_winner,
        "leaderboard": leaderboard,
        "consensus_bracket": consensus_rounds,
        "consensus_picks": consensus_picks,
        "participant_winners": participant_winners,
        "analytics": analytics,
    }


def _compute_analytics(
    leaderboard: list[dict[str, Any]],
    consensus_rounds: list[dict[str, Any]],
    consensus_picks: dict[str, int],
    song_round_history: dict[int, list[int]],
    valid_participants: list[tuple[dict[str, Any], dict[str, int]]],
    total_decisions: int,
    upset_decisions: int,
    skipped_decisions: int,
    total_rounds: int,
) -> dict[str, Any]:
    """Berechnet spannende Community-Analysen: Underdog, Overhyped, knappste Duelle,
    polarisierendste Songs, Künstler-Ranking, Mainstream/Hipster & Seelenverwandte.
    """
    n_voters = len(valid_participants)
    if n_voters == 0 or not leaderboard:
        return {}

    # 1. Seed vs. Turnier-Rang (Größter Aufsteiger / Underdog & Größter Absturz / Overhyped)
    ranked_with_delta = []
    for entry in leaderboard:
        seed = entry["song"]["seed"]
        rank = entry["rank"]
        delta = seed - rank  # positiv = besser als Discord-Seed (Underdog)
        ranked_with_delta.append({**entry, "seed_delta": delta})

    biggest_underdog = max(ranked_with_delta, key=lambda e: (e["seed_delta"], e["points"]))
    biggest_disappointment = min(ranked_with_delta, key=lambda e: (e["seed_delta"], -e["points"]))

    # 2. Polarisierenster Song (höchste Standardabweichung der erreichten Runden über alle Teilnehmer)
    most_polarizing = None
    if n_voters >= 2:
        polar_candidates = []
        for entry in leaderboard:
            hist = song_round_history.get(entry["song"]["id"], [])
            if len(hist) < 2:
                continue
            mean = sum(hist) / len(hist)
            variance = sum((x - mean) ** 2 for x in hist) / len(hist)
            std = round(math.sqrt(variance), 2)
            polar_candidates.append(
                {
                    "song": entry["song"],
                    "rank": entry["rank"],
                    "points": entry["points"],
                    "std_dev": std,
                    "min_round": min(hist),
                    "max_round": max(hist),
                    "avg_round": round(mean, 2),
                }
            )
        if polar_candidates:
            most_polarizing = max(polar_candidates, key=lambda x: (x["std_dev"], x["points"]))

    # 3. Knappste & Eindeutigste Duelle im Community-Konsens-Baum (mit echten H2H-Stimmen)
    all_duels = []
    for rnd in consensus_rounds:
        for m in rnd["matches"]:
            va, vb = m["votes_a"], m["votes_b"]
            tot = va + vb
            if tot <= 0:
                continue
            hi, lo = max(va, vb), min(va, vb)
            margin_pct = round(((hi - lo) / tot) * 100, 1)
            all_duels.append(
                {
                    "round_name": rnd["name"],
                    "round_idx": rnd["round_idx"],
                    "song_a": m["song_a"],
                    "song_b": m["song_b"],
                    "votes_a": va,
                    "votes_b": vb,
                    "total_votes": tot,
                    "winner_id": m["winner_id"],
                    "margin_pct": margin_pct,
                }
            )

    closest_duels = sorted(
        [d for d in all_duels if d["total_votes"] >= min(2, n_voters)],
        key=lambda d: (d["margin_pct"], -d["total_votes"], -d["round_idx"]),
    )[:5]

    dominant_duels = sorted(
        [d for d in all_duels if d["total_votes"] >= min(2, n_voters)],
        key=lambda d: (-d["margin_pct"], -d["total_votes"], -d["round_idx"]),
    )[:3]

    # 4. Verteilung der Platz-1-Stimmen (Champion-Verteilung)
    champion_distribution = [
        {
            "song": e["song"],
            "champion_votes": e["champion_votes"],
            "share_pct": round((e["champion_votes"] / n_voters) * 100, 1),
            "points": e["points"],
        }
        for e in leaderboard
        if e["champion_votes"] > 0
    ]
    champion_distribution.sort(key=lambda x: (-x["champion_votes"], -x["points"]))

    # 5. Top-Künstler-Ranking (aggregiert über alle Songs desselben Künstlers)
    artist_agg: dict[str, dict[str, Any]] = {}
    for e in leaderboard:
        artist = (e["song"].get("artist") or "").strip()
        if not artist:
            continue
        key = artist.lower()
        if key not in artist_agg:
            artist_agg[key] = {
                "artist": artist,
                "song_count": 0,
                "total_points": 0,
                "champion_votes": 0,
                "match_wins": 0,
                "match_losses": 0,
                "best_rank": e["rank"],
                "best_song_title": e["song"]["title"],
            }
        a = artist_agg[key]
        a["song_count"] += 1
        a["total_points"] += e["points"]
        a["champion_votes"] += e["champion_votes"]
        a["match_wins"] += e["match_wins"]
        a["match_losses"] += e["match_losses"]
        if e["rank"] < a["best_rank"]:
            a["best_rank"] = e["rank"]
            a["best_song_title"] = e["song"]["title"]

    top_artists = []
    for a in artist_agg.values():
        tot_m = a["match_wins"] + a["match_losses"]
        a["win_rate"] = round((a["match_wins"] / tot_m) * 100, 1) if tot_m > 0 else 0.0
        a["avg_points"] = round(a["total_points"] / a["song_count"], 1)
        top_artists.append(a)
    top_artists.sort(key=lambda x: (-x["total_points"], -x["win_rate"], x["best_rank"]))

    # 6. Teilnehmer-Vergleich (funktioniert sowohl bei gemeinsamem als auch bei eigenem Random-Baum!):
    #    Vergleicht die vergebenen Song-Punkte-Vektoren per Kosinus-Ähnlichkeit (0–100 %).
    def _cosine_pct(vec_a: dict[int, float], vec_b: dict[int, float], keys: list[int]) -> float:
        dot = sum(vec_a.get(k, 0.0) * vec_b.get(k, 0.0) for k in keys)
        mag_a = math.sqrt(sum(vec_a.get(k, 0.0) ** 2 for k in keys))
        mag_b = math.sqrt(sum(vec_b.get(k, 0.0) ** 2 for k in keys))
        if mag_a == 0.0 or mag_b == 0.0:
            return 0.0
        return round((dot / (mag_a * mag_b)) * 100.0, 1)

    song_ids = [e["song"]["id"] for e in leaderboard]
    server_vec: dict[int, float] = {e["song"]["id"]: float(e["points"]) for e in leaderboard}

    voter_agreement = []
    if song_ids:
        for p, v_pts in valid_participants:
            v_float = {k: float(v) for k, v in v_pts.items()}
            pct = _cosine_pct(v_float, server_vec, song_ids)
            voter_agreement.append(
                {
                    "participant_id": p["id"],
                    "username": p["username"],
                    "agreement_pct": pct,
                }
            )
        voter_agreement.sort(key=lambda x: (-x["agreement_pct"], x["username"].lower()))

    mainstream_voter = voter_agreement[0] if voter_agreement else None
    hipster_voter = voter_agreement[-1] if len(voter_agreement) >= 2 else None

    soulmates = None
    rivals = None
    if len(valid_participants) >= 2 and song_ids:
        pairs = []
        for i in range(len(valid_participants)):
            p1, v1 = valid_participants[i]
            v1_f = {k: float(v) for k, v in v1.items()}
            for j in range(i + 1, len(valid_participants)):
                p2, v2 = valid_participants[j]
                v2_f = {k: float(v) for k, v in v2.items()}
                pct = _cosine_pct(v1_f, v2_f, song_ids)
                pairs.append(
                    {
                        "user_a": p1["username"],
                        "user_b": p2["username"],
                        "similarity_pct": pct,
                    }
                )
        if pairs:
            pairs.sort(key=lambda x: (-x["similarity_pct"], x["user_a"].lower()))
            soulmates = pairs[0]
            if len(pairs) >= 2:
                rivals = pairs[-1]

    upset_rate = round((upset_decisions / total_decisions) * 100, 1) if total_decisions > 0 else 0.0
    avg_agreement = (
        round(sum(v["agreement_pct"] for v in voter_agreement) / len(voter_agreement), 1)
        if voter_agreement
        else 0.0
    )

    return {
        "summary": {
            "total_decisions": total_decisions,
            "upset_decisions": upset_decisions,
            "upset_rate": upset_rate,
            "skipped_decisions": skipped_decisions,
            "avg_consensus_agreement": avg_agreement,
            "unique_champions": len(champion_distribution),
            "total_rounds": total_rounds,
        },
        "biggest_underdog": biggest_underdog,
        "biggest_disappointment": biggest_disappointment,
        "most_polarizing": most_polarizing,
        "closest_duels": closest_duels,
        "dominant_duels": dominant_duels,
        "champion_distribution": champion_distribution,
        "top_artists": top_artists[:12],
        "voter_agreement": voter_agreement,
        "mainstream_voter": mainstream_voter,
        "hipster_voter": hipster_voter,
        "soulmates": soulmates,
        "rivals": rivals,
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
