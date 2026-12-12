"""Engagement features without Discord dependencies.

Covers kickoff prediction windows, monthly seasons, the excuse wall, goal of the
week, on-this-day moments, season Wrapped recaps and plain-English stat questions.
Everything is stored as small JSON files next to the match workbook.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import uuid
from collections import Counter
from datetime import datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from models import MatchRecord, MatchResult, PlayerStat, canonicalize_player_name
from predictions_manager import PredictionsManager
from stats import (
    calculate_match_motm_and_milestones,
    calculate_player_aggregates,
    calculate_potm_rankings,
    calculate_special_card_stats,
    extract_match_scores,
    get_calendar_month_bounds,
    get_calendar_week_bounds,
    get_match_player_conceded_goals,
    parse_match_datetime,
)

try:
    from groq import Groq
except ImportError:  # pragma: no cover - optional dependency
    Groq = None

LOGGER = logging.getLogger("efootball_bot.engagement")

WIN_RESULTS = (MatchResult.WIN, MatchResult.HOME_WIN)
LOSS_RESULTS = (MatchResult.LOSS, MatchResult.AWAY_WIN)

KICKOFF_STALE_AFTER = timedelta(hours=6)
MAX_GOAL_ENTRIES_PER_USER = 3
ON_THIS_DAY_POST_HOUR = 18

EXCUSE_PRESETS = [
    "Lag spike",
    "Battery died",
    "Konami script",
    "Teammate ball-hogged",
    "Touchscreen ghost tap",
    "Wi-Fi dropped",
    "Ref robbed us",
    "Sun in my eyes",
]


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


class JsonStore:
    """A small JSON document saved atomically. Corrupt files are set aside, not overwritten."""

    def __init__(self, path: Path, default_factory: Callable[[], dict]) -> None:
        self.path = Path(path)
        self._default = default_factory

    def load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except FileNotFoundError:
            pass
        except json.JSONDecodeError:
            corrupt = self.path.with_name(f"{self.path.stem}.corrupt-{datetime.now():%Y%m%d_%H%M%S}{self.path.suffix}")
            try:
                shutil.copy2(self.path, corrupt)
                LOGGER.warning("%s was unreadable; kept a copy at %s", self.path, corrupt)
            except OSError:
                LOGGER.warning("%s was unreadable", self.path)
        except OSError as exc:
            LOGGER.warning("Could not read %s: %s", self.path, exc)
        return self._default()

    def save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)


# ---------------------------------------------------------------------------
# Match helpers
# ---------------------------------------------------------------------------


def split_sides(match: MatchRecord) -> Tuple[List[PlayerStat], List[PlayerStat]]:
    """Returns (winning side, losing side); for draws, (first half, second half) in saved order."""
    stats = list(match.player_stats)
    winners = [s for s in stats if s.result in WIN_RESULTS]
    losers = [s for s in stats if s.result in LOSS_RESULTS]
    if winners and losers:
        return winners, losers
    half = len(stats) // 2
    return stats[:half], stats[half:]


def is_draw(match: MatchRecord) -> bool:
    return match.result == MatchResult.DRAW or not any(s.result in WIN_RESULTS for s in match.player_stats)


def team_names(stats: List[PlayerStat]) -> str:
    return " & ".join(canonicalize_player_name(s.player) for s in stats) or "?"


def describe_score(match: MatchRecord) -> str:
    """Plain scoreline with the winners first, e.g. 'Skan & Suri 4–2 Ashy & Annie'."""
    side_a, side_b = split_sides(match)
    hs, a_s = extract_match_scores(match)
    if is_draw(match):
        return f"{team_names(side_a)} {hs}–{a_s} {team_names(side_b)}"
    return f"{team_names(side_a)} {max(hs, a_s)}–{min(hs, a_s)} {team_names(side_b)}"


def player_outcome(stat: PlayerStat) -> str:
    if stat.result in WIN_RESULTS:
        return "W"
    if stat.result in LOSS_RESULTS:
        return "L"
    return "D"


def known_players(matches: List[MatchRecord]) -> List[str]:
    names = {canonicalize_player_name(s.player) for m in matches for s in m.player_stats}
    return sorted((n for n in names if n), key=str.lower)


def week_key(dt: datetime) -> str:
    """Identifies a Monday–Sunday week by its Monday, e.g. '2026-12-07'."""
    return get_calendar_week_bounds(reference_date=dt)[0].strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Kickoff prediction windows
# ---------------------------------------------------------------------------


class KickoffStore:
    """Holds the single active kickoff: the teams and when predictions close."""

    def __init__(self, data_dir: Path) -> None:
        self.store = JsonStore(Path(data_dir) / "kickoff.json", dict)

    def get(self) -> Optional[dict]:
        return self.store.load().get("active")

    def start(
        self,
        home: List[str],
        away: List[str],
        lock_minutes: int,
        creator_id: int,
        creator_name: str,
        now: Optional[datetime] = None,
    ) -> dict:
        now = now or datetime.now()
        kickoff = {
            "id": uuid.uuid4().hex[:8],
            "home": home,
            "away": away,
            "created_at": now.isoformat(timespec="seconds"),
            "locks_at": (now + timedelta(minutes=lock_minutes)).isoformat(timespec="seconds"),
            "creator_id": creator_id,
            "creator_name": creator_name,
        }
        data = self.store.load()
        data["active"] = kickoff
        self.store.save(data)
        return kickoff

    def clear(self) -> Optional[dict]:
        data = self.store.load()
        active = data.pop("active", None)
        self.store.save(data)
        return active


def kickoff_locks_at(kickoff: dict) -> datetime:
    return datetime.fromisoformat(kickoff["locks_at"])


def kickoff_is_open(kickoff: dict, now: Optional[datetime] = None) -> bool:
    return (now or datetime.now()) < kickoff_locks_at(kickoff)


def kickoff_is_stale(kickoff: dict, now: Optional[datetime] = None) -> bool:
    return (now or datetime.now()) > kickoff_locks_at(kickoff) + KICKOFF_STALE_AFTER


def kickoff_label(kickoff: dict) -> str:
    return f"{' & '.join(kickoff['home'])} (Home) vs {' & '.join(kickoff['away'])} (Away)"


def kickoff_matches_record(kickoff: dict, match: MatchRecord) -> bool:
    """True if the saved match was played by exactly the kickoff's players."""
    players = {canonicalize_player_name(s.player).lower() for s in match.player_stats}
    expected = {p.lower() for p in kickoff["home"] + kickoff["away"]}
    return bool(players) and players == expected


def kickoff_actual_result(kickoff: dict, match: MatchRecord, home_score: int, away_score: int) -> Tuple[str, int, int]:
    """The result from the kickoff's point of view, whichever side the screenshot called Home."""
    if is_draw(match):
        return "Draw", home_score, away_score
    winners = {canonicalize_player_name(s.player).lower() for s in match.player_stats if s.result in WIN_RESULTS}
    high, low = max(home_score, away_score), min(home_score, away_score)
    if winners == {p.lower() for p in kickoff["home"]}:
        return "Home Win", high, low
    return "Away Win", low, high


def resolve_kickoff(
    data_dir: Path,
    predictions: PredictionsManager,
    match: MatchRecord,
    home_score: int,
    away_score: int,
) -> Optional[dict]:
    """Scores the kickoff's predictions if this match is the kickoff's match, then closes it."""
    store = KickoffStore(data_dir)
    kickoff = store.get()
    if not kickoff or not kickoff_matches_record(kickoff, match):
        return None
    outcome, k_home, k_away = kickoff_actual_result(kickoff, match, home_score, away_score)
    winners = predictions.resolve_predictions(match.match_id, outcome, k_home, k_away)
    store.clear()
    return {"kickoff": kickoff, "winners": winners, "outcome": outcome, "score": f"{k_home}-{k_away}"}


# ---------------------------------------------------------------------------
# Monthly seasons
# ---------------------------------------------------------------------------


def season_key(dt: datetime) -> str:
    return f"{dt.year:04d}-{dt.month:02d}"


def parse_season_key(key: str) -> Optional[datetime]:
    m = re.fullmatch(r"\s*(\d{4})-(\d{1,2})\s*", key or "")
    if not m or not 1 <= int(m.group(2)) <= 12:
        return None
    return datetime(int(m.group(1)), int(m.group(2)), 15)


def season_bounds(key: str) -> Tuple[datetime, datetime]:
    ref = parse_season_key(key)
    if ref is None:
        raise ValueError(f"Unknown season '{key}'. Use the format YYYY-MM.")
    return get_calendar_month_bounds(reference_date=ref)


def season_label(key: str, short: bool = False) -> str:
    ref = parse_season_key(key)
    if ref is None:
        return key
    return ref.strftime("%b %Y").upper() if short else ref.strftime("%B %Y")


def previous_season_key(now: Optional[datetime] = None) -> str:
    start, _ = get_calendar_month_bounds(reference_date=now or datetime.now(), months_ago=1)
    return season_key(start)


def season_standings(matches: List[MatchRecord], key: str) -> List[dict]:
    """Season table: the Player of the Month ranking for that calendar month."""
    ref = parse_season_key(key)
    if ref is None:
        return []
    rankings, _, _ = calculate_potm_rankings(matches, reference_date=ref)
    return rankings


def seasons_with_matches(matches: List[MatchRecord]) -> List[str]:
    keys = {season_key(dt) for m in matches if (dt := parse_match_datetime(m.date))}
    return sorted(keys, reverse=True)


def build_champion_card(player: str, records: List[dict], matches: List[MatchRecord], key: str) -> Optional[dict]:
    """The champion's card: the Player of the Month special card in champion colours."""
    card = calculate_special_card_stats(player, records, matches, card_type="POTM")
    if not card:
        return None
    card["card_type"] = "CHAMPION"
    card["tier_label"] = f"CHAMPION · {season_label(key, short=True)}"
    return card


class SeasonStore:
    """Champions of finished seasons, with their card frozen as it was when they won."""

    def __init__(self, data_dir: Path) -> None:
        self.store = JsonStore(Path(data_dir) / "seasons.json", lambda: {"champions": {}})

    def all_champions(self) -> Dict[str, dict]:
        return self.store.load().get("champions", {})

    def get_champion(self, key: str) -> Optional[dict]:
        return self.all_champions().get(key)

    def record_champion(self, key: str, standing: dict, card: Optional[dict]) -> dict:
        data = self.store.load()
        entry = {
            "season": key,
            "player": standing["player"],
            "score": standing["score"],
            "goals": standing["goals"],
            "assists": standing["assists"],
            "wins": standing["wins"],
            "matches_played": standing["matches_played"],
            "card": card,
            "recorded_at": datetime.now().isoformat(timespec="seconds"),
        }
        data.setdefault("champions", {})[key] = entry
        self.store.save(data)
        return entry


def champion_for_season(
    key: str,
    matches: List[MatchRecord],
    records: List[dict],
    store: SeasonStore,
) -> Optional[dict]:
    """The stored champion, or one worked out now for seasons that ended before seasons existed."""
    stored = store.get_champion(key)
    if stored:
        return stored
    standings = season_standings(matches, key)
    if not standings:
        return None
    winner = standings[0]
    return {
        "season": key,
        "player": winner["player"],
        "score": winner["score"],
        "goals": winner["goals"],
        "assists": winner["assists"],
        "wins": winner["wins"],
        "matches_played": winner["matches_played"],
        "card": build_champion_card(winner["player"], records, matches, key),
    }


# ---------------------------------------------------------------------------
# Excuse wall
# ---------------------------------------------------------------------------


class ExcuseStore:
    """Excuses filed for matches, with votes for the worst one (one vote per person per match)."""

    def __init__(self, data_dir: Path) -> None:
        self.store = JsonStore(Path(data_dir) / "excuses.json", lambda: {"excuses": []})

    def all(self) -> List[dict]:
        return self.store.load().get("excuses", [])

    def add(self, match_id: str, user_id: int, user_name: str, text: str, now: Optional[datetime] = None) -> dict:
        text = " ".join(text.split())[:150]
        if not text:
            raise ValueError("The excuse is empty.")
        data = self.store.load()
        excuses = data.setdefault("excuses", [])
        for e in excuses:
            if e["match_id"] == match_id and e["user_id"] == user_id:
                e.update(text=text, user_name=user_name, votes=[])
                self.store.save(data)
                return e
        entry = {
            "id": uuid.uuid4().hex[:8],
            "match_id": match_id,
            "user_id": user_id,
            "user_name": user_name,
            "text": text,
            "created_at": (now or datetime.now()).isoformat(timespec="seconds"),
            "votes": [],
        }
        excuses.append(entry)
        self.store.save(data)
        return entry

    def for_match(self, match_id: str) -> List[dict]:
        return [e for e in self.all() if e["match_id"] == match_id]

    def between(self, start: datetime, end: datetime) -> List[dict]:
        return [e for e in self.all() if start <= datetime.fromisoformat(e["created_at"]) <= end]

    def vote(self, excuse_id: str, voter_id: int) -> Tuple[bool, str]:
        data = self.store.load()
        excuses = data.get("excuses", [])
        target = next((e for e in excuses if e["id"] == excuse_id), None)
        if target is None:
            return False, "That excuse no longer exists."
        if target["user_id"] == voter_id:
            return False, "You can't vote for your own excuse."
        for e in excuses:
            if e["match_id"] == target["match_id"] and voter_id in e["votes"]:
                e["votes"].remove(voter_id)
        target["votes"].append(voter_id)
        self.store.save(data)
        return True, f"Voted for {target['user_name']}'s excuse."


def rank_excuses(excuses: List[dict]) -> List[dict]:
    return sorted(excuses, key=lambda e: (-len(e["votes"]), e["created_at"]))


# ---------------------------------------------------------------------------
# Goal of the week
# ---------------------------------------------------------------------------


class GoalStore:
    """Goal clips entered for each week, and the votes on them (one vote per person per week)."""

    def __init__(self, data_dir: Path) -> None:
        self.store = JsonStore(Path(data_dir) / "goals_of_week.json", lambda: {"entries": []})

    def for_week(self, key: str) -> List[dict]:
        return [e for e in self.store.load().get("entries", []) if e["week"] == key]

    def count_for_user(self, key: str, user_id: int) -> int:
        return sum(1 for e in self.for_week(key) if e["user_id"] == user_id)

    def add(
        self,
        user_id: int,
        user_name: str,
        url: str,
        description: str = "",
        scorer: str = "",
        now: Optional[datetime] = None,
    ) -> dict:
        now = now or datetime.now()
        key = week_key(now)
        if self.count_for_user(key, user_id) >= MAX_GOAL_ENTRIES_PER_USER:
            raise ValueError(f"You've already entered {MAX_GOAL_ENTRIES_PER_USER} goals this week.")
        data = self.store.load()
        entry = {
            "id": uuid.uuid4().hex[:8],
            "week": key,
            "user_id": user_id,
            "user_name": user_name,
            "scorer": scorer,
            "description": " ".join(description.split())[:100],
            "url": url,
            "created_at": now.isoformat(timespec="seconds"),
            "votes": [],
        }
        data.setdefault("entries", []).append(entry)
        self.store.save(data)
        return entry

    def vote(self, entry_id: str, voter_id: int) -> Tuple[bool, str]:
        data = self.store.load()
        entries = data.get("entries", [])
        target = next((e for e in entries if e["id"] == entry_id), None)
        if target is None:
            return False, "That entry no longer exists."
        if target["user_id"] == voter_id:
            return False, "You can't vote for your own entry."
        for e in entries:
            if e["week"] == target["week"] and voter_id in e["votes"]:
                e["votes"].remove(voter_id)
        target["votes"].append(voter_id)
        self.store.save(data)
        return True, "Vote counted."

    def winner(self, key: str) -> Optional[dict]:
        voted = [e for e in self.for_week(key) if e["votes"]]
        if not voted:
            return None
        return sorted(voted, key=lambda e: (-len(e["votes"]), e["created_at"]))[0]


# ---------------------------------------------------------------------------
# Automation state
# ---------------------------------------------------------------------------


class EngagementState:
    """Remembers which automatic posts have already gone out."""

    def __init__(self, data_dir: Path) -> None:
        self.store = JsonStore(Path(data_dir) / "engagement_state.json", dict)

    def done(self, kind: str, key: str) -> bool:
        return key in self.store.load().get(kind, [])

    def mark(self, kind: str, key: str) -> None:
        data = self.store.load()
        keys = data.setdefault(kind, [])
        if key not in keys:
            keys.append(key)
            data[kind] = keys[-60:]
            self.store.save(data)


# ---------------------------------------------------------------------------
# On this day
# ---------------------------------------------------------------------------


def _ago_phrase(months: int) -> str:
    if months % 12 == 0:
        years = months // 12
        return "1 year ago" if years == 1 else f"{years} years ago"
    return "1 month ago" if months == 1 else f"{months} months ago"


def find_on_this_day(matches: List[MatchRecord], today: Optional[datetime] = None) -> Optional[dict]:
    """The best individual performance on this calendar day in an earlier month."""
    today = today or datetime.now()
    best: Optional[Tuple[Tuple[float, int, int], dict]] = None
    for m in matches:
        dt = parse_match_datetime(m.date)
        if dt is None or dt.day != today.day or (dt.year, dt.month) >= (today.year, today.month):
            continue
        months_ago = (today.year - dt.year) * 12 + today.month - dt.month
        for s in m.player_stats:
            impact = s.goals + 0.7 * s.assists
            if impact <= 0:
                continue
            rank = (impact, s.goals, -months_ago)
            if best is None or rank > best[0]:
                best = (rank, {"match": m, "date": dt, "stat": s, "months_ago": months_ago})
    if best is None:
        return None
    found = best[1]
    stat: PlayerStat = found["stat"]
    name = canonicalize_player_name(stat.player)
    parts = []
    if stat.goals:
        parts.append(f"scored **{stat.goals}**")
    if stat.assists:
        parts.append(f"set up **{stat.assists}**")
    outcome = {"W": "won", "L": "lost", "D": "drew"}[player_outcome(stat)]  # e.g. "...and won Skan & Suri 4–1 ..."
    found["player"] = name
    found["text"] = (
        f"**{_ago_phrase(found['months_ago'])}** ({found['date']:%d %b %Y}), **{name}** "
        f"{', '.join(parts)} and {outcome} {describe_score(found['match'])}."
    )
    return found


# ---------------------------------------------------------------------------
# Season Wrapped
# ---------------------------------------------------------------------------


def calculate_season_wrapped(player: str, matches: List[MatchRecord], key: str) -> Optional[dict]:
    """A player's season in numbers: record, best match, partner, nemesis, rank and awards."""
    canonical = canonicalize_player_name(player)
    target = canonical.lower()
    start, end = season_bounds(key)

    apps: List[dict] = []
    partner_matches: Counter = Counter()
    partner_wins: Counter = Counter()
    opponent_matches: Counter = Counter()
    opponent_losses: Counter = Counter()
    motm_awards = 0

    for m in matches:
        dt = parse_match_datetime(m.date)
        if dt is None or not start <= dt <= end:
            continue
        side_a, side_b = split_sides(m)
        for mine, theirs in ((side_a, side_b), (side_b, side_a)):
            me = next((s for s in mine if canonicalize_player_name(s.player).lower() == target), None)
            if me is None:
                continue
            outcome = player_outcome(me)
            apps.append({"match": m, "date": dt, "stat": me, "outcome": outcome})
            for s in mine:
                mate = canonicalize_player_name(s.player)
                if mate.lower() != target:
                    partner_matches[mate] += 1
                    partner_wins[mate] += outcome == "W"
            for s in theirs:
                opp = canonicalize_player_name(s.player)
                opponent_matches[opp] += 1
                opponent_losses[opp] += outcome == "L"
            motm = calculate_match_motm_and_milestones(m, [m]).get("motm")
            if motm and motm["player"].lower() == target:
                motm_awards += 1
            break

    if not apps:
        return None

    goals = sum(a["stat"].goals for a in apps)
    assists = sum(a["stat"].assists for a in apps)
    wins = sum(a["outcome"] == "W" for a in apps)
    losses = sum(a["outcome"] == "L" for a in apps)
    draws = len(apps) - wins - losses

    best = max(apps, key=lambda a: (a["stat"].goals + 0.7 * a["stat"].assists, a["stat"].goals, a["outcome"] == "W"))
    partner = max(partner_matches, key=lambda p: (partner_wins[p], partner_matches[p]), default=None)
    nemesis_pool = [p for p in opponent_losses if opponent_losses[p] > 0]
    nemesis = max(nemesis_pool, key=lambda p: (opponent_losses[p], -opponent_matches[p]), default=None)

    standings = season_standings(matches, key)
    rank = next((i for i, r in enumerate(standings, start=1) if r["player"].lower() == target), None)

    return {
        "player": canonical,
        "season": key,
        "season_label": season_label(key),
        "matches_played": len(apps),
        "goals": goals,
        "assists": assists,
        "wins": wins,
        "draws": draws,
        "losses": losses,
        "win_rate": round(100.0 * wins / len(apps), 1),
        "hattricks": sum(a["stat"].goals >= 3 for a in apps),
        "clean_sheets": sum(
            a["outcome"] == "W" and get_match_player_conceded_goals(a["match"], a["stat"]) == 0 for a in apps
        ),
        "motm_awards": motm_awards,
        "best_match": {
            "goals": best["stat"].goals,
            "assists": best["stat"].assists,
            "outcome": best["outcome"],
            "scoreline": describe_score(best["match"]),
            "date": best["date"].strftime("%d %b"),
        },
        "partner": (
            {"player": partner, "wins": partner_wins[partner], "matches": partner_matches[partner]} if partner else None
        ),
        "nemesis": (
            {"player": nemesis, "losses": opponent_losses[nemesis], "matches": opponent_matches[nemesis]}
            if nemesis
            else None
        ),
        "rank": rank,
        "ranked_players": len(standings),
    }


# ---------------------------------------------------------------------------
# Ask the bot
# ---------------------------------------------------------------------------


def build_stats_context(matches: List[MatchRecord], now: Optional[datetime] = None) -> str:
    """A compact text summary of all stats for the language model to answer from."""
    now = now or datetime.now()
    lines: List[str] = []

    all_stats = [s for m in matches for s in m.player_stats]
    aggs = calculate_player_aggregates(all_stats, matches=matches) if all_stats else {}
    lines.append("CAREER (player: matches, goals, assists, wins-draws-losses, win%, clean sheets, hat-tricks)")
    for a in sorted(aggs.values(), key=lambda a: -a.matches_played):
        lines.append(
            f"{a.player}: {a.matches_played} MP, {a.goals} G, {a.assists} A, {a.wins}-{a.draws}-{a.losses}, "
            f"{a.win_rate:.0f}% WR, {a.clean_sheets} CS, {a.hattricks} HT"
        )

    together: Dict[Tuple[str, str], List[int]] = {}
    against: Dict[Tuple[str, str], List[int]] = {}
    for m in matches:
        side_a, side_b = split_sides(m)
        draw = is_draw(m)
        names_a = sorted({canonicalize_player_name(s.player) for s in side_a})
        names_b = sorted({canonicalize_player_name(s.player) for s in side_b})
        for names, won in ((names_a, not draw), (names_b, False)):
            for pair in combinations(names, 2):
                rec = together.setdefault(pair, [0, 0])
                rec[0] += 1
                rec[1] += won
        for x in names_a:
            for y in names_b:
                pair = tuple(sorted((x, y)))
                rec = against.setdefault(pair, [0, 0, 0])
                rec[0] += 1
                if not draw:
                    rec[1 if pair[0] == x else 2] += 1

    lines.append("\nPARTNERSHIPS, same team (pair: matches together, wins together)")
    for (x, y), (n, w) in sorted(together.items(), key=lambda kv: -kv[1][0]):
        lines.append(f"{x} + {y}: {n} together, {w} wins")
    lines.append("\nHEAD TO HEAD, opposite teams (pair: matches, wins for first, wins for second)")
    for (x, y), (n, wx, wy) in sorted(against.items(), key=lambda kv: -kv[1][0]):
        lines.append(f"{x} vs {y}: {n} matches, {x} won {wx}, {y} won {wy}")

    best_games = sorted(
        ((s, m) for m in matches for s in m.player_stats),
        key=lambda sm: (sm[0].goals + sm[0].assists, sm[0].goals),
        reverse=True,
    )[:5]
    lines.append("\nBEST SINGLE-MATCH PERFORMANCES")
    for s, m in best_games:
        lines.append(f"{canonicalize_player_name(s.player)}: {s.goals} G {s.assists} A on {m.date[:10]} ({describe_score(m)})")

    key = season_key(now)
    lines.append(f"\nCURRENT SEASON {season_label(key)} STANDINGS (score = 0.4 goals + 0.4 assists + 0.2 wins)")
    for i, r in enumerate(season_standings(matches, key)[:8], start=1):
        lines.append(f"{i}. {r['player']}: {r['score']:.2f} pts, {r['goals']} G, {r['assists']} A, {r['wins']} W, {r['matches_played']} MP")

    lines.append("\nLAST 10 MATCHES (date: scoreline, player goals/assists)")
    for m in matches[-10:]:
        detail = ", ".join(f"{canonicalize_player_name(s.player)} {s.goals}G {s.assists}A" for s in m.player_stats)
        lines.append(f"{m.date[:16]}: {describe_score(m)} | {detail}")

    lines.append(f"\nTotal matches recorded: {len(matches)}. Today is {now:%d %b %Y}.")
    return "\n".join(lines)


def _strip_reasoning(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def _chat_completion(messages: List[dict], keys: List[str], model: str, timeout: float) -> Optional[str]:
    """Blocking Groq call with key failover (SDK first, plain HTTP as a fallback)."""
    for idx, key in enumerate(keys, start=1):
        if Groq is not None:
            try:
                client = Groq(api_key=key, timeout=timeout)
                response = client.chat.completions.create(
                    model=model, messages=messages, max_tokens=500, temperature=0.2
                )
                content = response.choices[0].message.content
                if content:
                    return content
            except Exception as exc:
                LOGGER.warning("Ask key #%d failed via SDK: %s", idx, exc)
        try:
            import httpx

            with httpx.Client(timeout=timeout) as http:
                r = http.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json={"model": model, "messages": messages, "max_tokens": 500, "temperature": 0.2},
                )
            if r.status_code == 200:
                content = r.json()["choices"][0]["message"]["content"]
                if content:
                    return content
            else:
                LOGGER.warning("Ask key #%d returned HTTP %d", idx, r.status_code)
        except Exception as exc:
            LOGGER.warning("Ask key #%d failed via HTTP: %s", idx, exc)
    return None


async def answer_question(
    question: str,
    context: str,
    keys: List[str],
    model: str,
    asker: Optional[str] = None,
    timeout: float = 20.0,
) -> Optional[str]:
    """Answers a stats question from the context only. Returns None if no answer could be fetched."""
    if not keys:
        return None
    who = (
        f"The person asking plays as {asker}; read 'I', 'me' and 'my' as {asker}."
        if asker
        else "The person asking is not linked to a player; if the question says 'I' or 'me', ask them to name their player."
    )
    system = (
        "You answer questions about a group of friends' eFootball co-op match stats. "
        "Use only the data provided. If the data can't answer the question, say so in one sentence. "
        "Never invent numbers. Keep answers under 120 words, friendly, and plain text with at most a short list. "
        + who
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": f"DATA\n{context}\n\nQUESTION\n{question}"},
    ]
    content = await asyncio.to_thread(_chat_completion, messages, keys, model, timeout)
    if not content:
        return None
    return _strip_reasoning(content)[:1800] or None
