"""KO-Turnier-Validierung, Punkteberechnung, Community-Konsens-Baum & Gesamtsieger-Auswertung."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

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


def validate_and_clean_picks(
    slots: list[dict[str, Any] | None], raw_picks: dict[str, Any]
) -> tuple[dict[str, int], int | None, bool]:
    """Validiert Picks eines Teilnehmers entlang des KO-Baums (inkl. automatischer Freilose)
    und bereinigt veraltete Folge-Picks.

    Returns: (clean_picks, winner_song_id, is_completed)
    """
    size = len(slots)
    if size < 2 or (size & (size - 1)) != 0:
        return {}, None, False

    real_songs = [s for s in slots if s is not None]
    if len(real_songs) < 2:
        return {}, None, False

    total_rounds = int(math.log2(size))
    clean: dict[str, int] = {}
    resolved: dict[str, int] = {}

    for r in range(total_rounds):
        matches_in_round = size // (2 ** (r + 1))
        for m in range(matches_in_round):
            match_key = f"r{r}-m{m}"
            comp_a, comp_b = _resolve_match_pair(slots, resolved, r, m)

            # Freilos (Bye) in Runde 0 -> einziger Teilnehmer rückt automatisch weiter
            if r == 0 and (comp_a is None) != (comp_b is None):
                resolved[match_key] = comp_a if comp_a is not None else comp_b  # type: ignore[assignment]
                continue

            if comp_a is None or comp_b is None:
                continue

            chosen = raw_picks.get(match_key)
            try:
                chosen_int = int(chosen) if chosen is not None else None
            except (TypeError, ValueError):
                chosen_int = None

            if chosen_int in (comp_a, comp_b):
                clean[match_key] = chosen_int
                resolved[match_key] = chosen_int

    final_key = f"r{total_rounds - 1}-m0"
    winner_song_id = resolved.get(final_key)
    expected_picks = len(real_songs) - 1
    is_completed = len(clean) == expected_picks and winner_song_id is not None
    return clean, winner_song_id, is_completed


def evaluate_tournament(
    slots: list[dict[str, Any] | None],
    participants: list[dict[str, Any]],
    scoring_mode: str = DEFAULT_SCORING_MODE,
) -> dict[str, Any]:
    """Berechnet Gesamtsieger, Rangliste, Community-Konsens-Baum, Analysen & Teilnehmer-Übersicht
    (unterstützt sowohl reine Zweierpotenz-Bäume als auch Play-In-/Freilos-Bäume wie 83 Songs).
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
    valid_participants: list[tuple[dict[str, Any], dict[str, int]]] = []
    total_decisions = 0
    upset_decisions = 0

    participant_winners: list[dict[str, Any]] = []

    for p in completed:
        clean_picks, winner_id, is_done = validate_and_clean_picks(slots, p.get("picks") or {})
        if not is_done or winner_id is None:
            continue
        valid_participants.append((p, clean_picks))

        furthest_round: dict[int, int] = {s["id"]: 0 for s in real_songs}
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
                comp_a, comp_b = _resolve_match_pair(slots, resolved, r, m)

                # Automatisches Freilos in Runde 0
                if r == 0 and (comp_a is None) != (comp_b is None):
                    bye_winner = comp_a if comp_a is not None else comp_b
                    assert bye_winner is not None
                    resolved[key] = bye_winner
                    furthest_round[bye_winner] = max(furthest_round[bye_winner], 1)
                    continue

                w = clean_picks.get(key)
                if w is None or comp_a is None or comp_b is None:
                    continue
                resolved[key] = w
                loser = comp_b if w == comp_a else comp_a

                total_decisions += 1
                if songs_by_id[w]["seed"] > songs_by_id[loser]["seed"]:
                    upset_decisions += 1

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
            song_round_history[sid].append(reached)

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

    # 6. Teilnehmer-Vergleich: Mainstream-König, Hipster-Award, Musik-Seelenverwandte & Rivalen
    voter_agreement = []
    match_keys = list(consensus_picks.keys())
    if match_keys:
        for p, picks in valid_participants:
            same = sum(1 for k in match_keys if picks.get(k) == consensus_picks.get(k))
            pct = round((same / len(match_keys)) * 100, 1)
            voter_agreement.append(
                {
                    "participant_id": p["id"],
                    "username": p["username"],
                    "agreement_pct": pct,
                    "matching_picks": same,
                    "total_matches": len(match_keys),
                }
            )
        voter_agreement.sort(key=lambda x: (-x["agreement_pct"], x["username"].lower()))

    mainstream_voter = voter_agreement[0] if voter_agreement else None
    hipster_voter = voter_agreement[-1] if len(voter_agreement) >= 2 else None

    soulmates = None
    rivals = None
    if len(valid_participants) >= 2 and match_keys:
        pairs = []
        for i in range(len(valid_participants)):
            p1, picks1 = valid_participants[i]
            for j in range(i + 1, len(valid_participants)):
                p2, picks2 = valid_participants[j]
                same = sum(1 for k in match_keys if picks1.get(k) == picks2.get(k))
                pct = round((same / len(match_keys)) * 100, 1)
                pairs.append(
                    {
                        "user_a": p1["username"],
                        "user_b": p2["username"],
                        "similarity_pct": pct,
                        "same_picks": same,
                        "total_matches": len(match_keys),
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
