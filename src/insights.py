"""Group-wide tables, awards and yearly review, worked out from saved matches. No Discord code."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from itertools import combinations
from typing import Dict, List, Optional, Tuple

from engagement import (
    describe_score,
    is_draw,
    player_outcome,
    rank_excuses,
    season_bounds,
    season_key,
    season_label,
    season_standings,
    split_sides,
)
from models import MatchRecord, PlayerStat, canonicalize_player_name
from stats import (
    LOSS_EXEMPT_MATCH_IDS,
    extract_match_scores,
    get_match_player_conceded_goals,
    parse_match_datetime,
)

CLUTCH_MIN_GAMES = 5
DEFENCE_MIN_GAMES = 5
DUO_MIN_GAMES = 3
# Sessions run past midnight, so a "night" lasts until 6am
NIGHT_ENDS_AT = timedelta(hours=6)


def _name(stat: PlayerStat) -> str:
    return canonicalize_player_name(stat.player)


def _counts(match: MatchRecord, stat: PlayerStat) -> bool:
    """False for the losing side of a loss-exempt match, matching the leaderboard."""
    return not (match.match_id in LOSS_EXEMPT_MATCH_IDS and player_outcome(stat) == "L")


def _appearances(matches: List[MatchRecord]) -> Counter:
    return Counter(_name(s) for m in matches for s in m.player_stats if _counts(m, s))


def _margin(match: MatchRecord) -> int:
    hs, a_s = extract_match_scores(match)
    return abs(hs - a_s)


def matches_between(matches: List[MatchRecord], start: datetime, end: datetime) -> List[MatchRecord]:
    return [m for m in matches if (dt := parse_match_datetime(m.date)) and start <= dt <= end]


# ---------------------------------------------------------------------------
# Who beats who
# ---------------------------------------------------------------------------


def calculate_matchup_grid(matches: List[MatchRecord]) -> dict:
    """Every player's [wins, draws, losses] against every opponent they have faced."""
    cells: Dict[Tuple[str, str], List[int]] = {}
    for m in matches:
        side_a, side_b = split_sides(m)
        for mine, theirs in ((side_a, side_b), (side_b, side_a)):
            for me in mine:
                if not _counts(m, me):
                    continue
                column = {"W": 0, "D": 1, "L": 2}["D" if is_draw(m) else player_outcome(me)]
                for opp in theirs:
                    cells.setdefault((_name(me), _name(opp)), [0, 0, 0])[column] += 1
    played = _appearances(matches)
    involved = {p for pair in cells for p in pair}
    return {"players": sorted(involved, key=lambda p: (-played[p], p.lower())), "cells": cells}


# ---------------------------------------------------------------------------
# Clutch table
# ---------------------------------------------------------------------------


def calculate_clutch(matches: List[MatchRecord]) -> dict:
    """Records in matches decided by exactly one goal."""
    close = [m for m in matches if _margin(m) == 1 and not is_draw(m)]
    table: Dict[str, dict] = {}
    for m in close:
        for s in m.player_stats:
            if not _counts(m, s):
                continue
            row = table.setdefault(_name(s), {"player": _name(s), "played": 0, "wins": 0, "goals": 0, "assists": 0})
            row["played"] += 1
            row["wins"] += player_outcome(s) == "W"
            row["goals"] += s.goals
            row["assists"] += s.assists
    for row in table.values():
        row["losses"] = row["played"] - row["wins"]
        row["win_rate"] = round(100.0 * row["wins"] / row["played"], 1)
    rows = sorted(table.values(), key=lambda r: (-r["win_rate"], -r["wins"], r["player"].lower()))
    return {
        "matches": len(close),
        "total_matches": len(matches),
        "ranked": [r for r in rows if r["played"] >= CLUTCH_MIN_GAMES],
        "unranked": [r for r in rows if r["played"] < CLUTCH_MIN_GAMES],
    }


# ---------------------------------------------------------------------------
# Season race
# ---------------------------------------------------------------------------


def calculate_race(matches: List[MatchRecord], key: str) -> Optional[dict]:
    """Running goal and assist totals after each match day of a month."""
    start, end = season_bounds(key)
    by_day: Dict[datetime, List[MatchRecord]] = {}
    for m in matches_between(matches, start, end):
        dt = parse_match_datetime(m.date)
        by_day.setdefault(datetime(dt.year, dt.month, dt.day), []).append(m)
    if not by_day:
        return None

    totals: Dict[str, List[int]] = {}
    days: List[dict] = []
    for day in sorted(by_day):
        for m in by_day[day]:
            for s in m.player_stats:
                entry = totals.setdefault(_name(s), [0, 0])
                entry[0] += s.goals
                entry[1] += s.assists
        days.append({"date": day, "totals": {p: tuple(v) for p, v in totals.items()}})
    return {"season": key, "season_label": season_label(key), "days": days}


# ---------------------------------------------------------------------------
# Awards
# ---------------------------------------------------------------------------


def _leaders(values: Dict[str, float], lowest: bool = False) -> Tuple[List[str], float]:
    """Everyone tied for the best value."""
    best = min(values.values()) if lowest else max(values.values())
    return sorted((p for p, v in values.items() if v == best), key=str.lower), best


def _duo_records(matches: List[MatchRecord]) -> Dict[Tuple[str, str], List[int]]:
    """Same-team pairs mapped to [matches together, wins together]."""
    duos: Dict[Tuple[str, str], List[int]] = {}
    for m in matches:
        for side in split_sides(m):
            counted = {_name(s): s for s in side if _counts(m, s)}
            for pair in combinations(sorted(counted, key=str.lower), 2):
                rec = duos.setdefault(pair, [0, 0])
                rec[0] += 1
                rec[1] += player_outcome(counted[pair[0]]) == "W"
    return duos


def best_duo(matches: List[MatchRecord]) -> Optional[dict]:
    eligible = {p: r for p, r in _duo_records(matches).items() if r[0] >= DUO_MIN_GAMES and r[1] > 0}
    if not eligible:
        return None
    pair, (played, wins) = max(eligible.items(), key=lambda kv: (kv[1][1], kv[1][1] / kv[1][0]))
    return {"players": list(pair), "played": played, "wins": wins}


def _totals(matches: List[MatchRecord], field: str) -> Dict[str, int]:
    out: Counter = Counter()
    for m in matches:
        for s in m.player_stats:
            out[_name(s)] += getattr(s, field)
    return {p: v for p, v in out.items() if v > 0}


def _award(title: str, winners: List[str], detail: str) -> dict:
    return {"title": title, "winners": winners, "detail": detail}


def calculate_awards(matches: List[MatchRecord], excuses: List[dict], key: str) -> Optional[dict]:
    """The month's champion, Golden Boot, Playmaker, Duo, Defence and Worst Excuse."""
    start, end = season_bounds(key)
    month = matches_between(matches, start, end)
    if not month:
        return None
    awards: List[dict] = []

    standings = season_standings(matches, key)
    if standings:
        top = standings[0]
        awards.append(_award("Season Champion", [top["player"]], f"{top['score']:.2f} season points"))

    for field, title in (("goals", "Golden Boot"), ("assists", "Best Playmaker")):
        values = _totals(month, field)
        if values:
            winners, best = _leaders(values)
            awards.append(_award(title, winners, f"{best} {field}"))

    duo = best_duo(month)
    if duo:
        awards.append(_award("Best Duo", duo["players"], f"{duo['wins']} wins in {duo['played']} matches together"))

    conceded: Dict[str, List[int]] = {}
    for m in month:
        for s in m.player_stats:
            if _counts(m, s):
                rec = conceded.setdefault(_name(s), [0, 0])
                rec[0] += get_match_player_conceded_goals(m, s)
                rec[1] += 1
    averages = {p: round(c / n, 2) for p, (c, n) in conceded.items() if n >= DEFENCE_MIN_GAMES}
    if averages:
        winners, best = _leaders(averages, lowest=True)
        awards.append(_award("Best Defence", winners, f"{best:.2f} goals conceded per match"))

    voted = [e for e in excuses if e["votes"] and start <= datetime.fromisoformat(e["created_at"]) <= end]
    if voted:
        worst = rank_excuses(voted)[0]
        votes = len(worst["votes"])
        awards.append(
            _award("Worst Excuse", [worst["user_name"]], f"\"{worst['text']}\" ({votes} vote{'s' if votes != 1 else ''})")
        )

    return {"season": key, "season_label": season_label(key), "matches": len(month), "awards": awards}


# ---------------------------------------------------------------------------
# Year in review
# ---------------------------------------------------------------------------


def calculate_year_review(
    matches: List[MatchRecord],
    excuses: List[dict],
    year: int,
    champions: Optional[Dict[str, dict]] = None,
    now: Optional[datetime] = None,
) -> Optional[dict]:
    """The whole group's year. `champions` are the stored season winners, which take priority."""
    now = now or datetime.now()
    champions = champions or {}
    games = matches_between(matches, datetime(year, 1, 1), datetime(year, 12, 31, 23, 59, 59))
    if not games:
        return None
    stats = [(m, s) for m in games for s in m.player_stats]
    dates = sorted(parse_match_datetime(m.date) for m in games)

    def _top(values: Dict[str, int]) -> Optional[dict]:
        if not values:
            return None
        winners, best = _leaders(values)
        return {"players": winners, "value": best}

    wins = Counter(_name(s) for m, s in stats if player_outcome(s) == "W")
    nights = Counter((parse_match_datetime(m.date) - NIGHT_ENDS_AT).date() for m in games)
    night, night_count = max(nights.items(), key=lambda kv: (kv[1], kv[0]))
    biggest = max(games, key=_margin)
    _, best_stat = max(stats, key=lambda ms: (ms[1].goals + ms[1].assists, ms[1].goals))
    best_match = next(m for m, s in stats if s is best_stat)

    months = []
    for key in sorted({season_key(d) for d in dates}):
        if key >= season_key(now):
            continue
        champ = champions.get(key)
        standings = [] if champ else season_standings(matches, key)
        if champ or standings:
            months.append({"label": season_label(key), "player": (champ or standings[0])["player"]})

    return {
        "year": year,
        "so_far": year >= now.year,
        "first_date": dates[0],
        "matches": len(games),
        "nights": len(nights),
        "players": len({_name(s) for _, s in stats}),
        "goals": sum(s.goals for _, s in stats),
        "assists": sum(s.assists for _, s in stats),
        "hattricks": sum(s.goals >= 3 for _, s in stats),
        "one_goal_matches": sum(_margin(m) == 1 for m in games),
        "top_scorer": _top(_totals(games, "goals")),
        "top_assister": _top(_totals(games, "assists")),
        "most_wins": _top(dict(wins)),
        "most_matches": _top(dict(_appearances(games))),
        "best_duo": best_duo(games),
        "biggest_win": {"scoreline": describe_score(biggest), "date": parse_match_datetime(biggest.date)},
        "best_performance": {
            "player": _name(best_stat),
            "goals": best_stat.goals,
            "assists": best_stat.assists,
            "date": parse_match_datetime(best_match.date),
        },
        "busiest_night": {"date": night, "matches": night_count},
        "champions": months,
        "excuses": sum(str(e.get("created_at", "")).startswith(str(year)) for e in excuses),
    }
