"""Tests for the grid, clutch table, race, awards, year review and player list."""

from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from excel_manager import ExcelManager
from insight_commands import (
    announce_awards_if_due,
    announce_year_review_if_due,
    apply_alias,
    awards_slides,
    build_awards_embed,
    build_clutch_embed,
    build_year_embed,
    year_slides,
)
from insights import (
    calculate_awards,
    calculate_clutch,
    calculate_matchup_grid,
    calculate_race,
    calculate_year_review,
)
from models import MatchRecord, MatchResult, PlayerStat, canonicalize_player_name, registered_players
from roster import add_alias, add_player, check_alias, load_roster, remove_alias
from visuals import render_matchup_grid, render_race_gif, render_slideshow_gif


def _match(match_id, date, winners, losers, score=(2, 1)):
    """winners/losers are (name, goals, assists) tuples; the winners are the home side."""
    stats = [PlayerStat(n, g, a, MatchResult.WIN) for n, g, a in winners]
    stats += [PlayerStat(n, g, a, MatchResult.LOSS) for n, g, a in losers]
    names = [" & ".join(n for n, _, _ in side) for side in (winners, losers)]
    return MatchRecord(
        match_id=match_id,
        date=date,
        result=MatchResult.HOME_WIN,
        submitted_by="Tester",
        notes=f"Score: {names[0]} {score[0]} - {score[1]} {names[1]} (Home Win)",
        player_stats=stats,
    )


def _month(prefix="2026-12", count=6):
    """Skan & Suri beat Ashy & Annie by one goal in every match."""
    return [
        _match(f"M{i}", f"{prefix}-{i + 1:02d} 01:00:00", [("Skan", 2, 0), ("Suri", 0, 2)], [("Ashy", 1, 0), ("Annie", 0, 1)])
        for i in range(count)
    ]


def test_matchup_grid_counts_each_side() -> None:
    grid = calculate_matchup_grid(_month(count=3))
    assert grid["cells"][("Skan", "Ashy")] == [3, 0, 0]
    assert grid["cells"][("Ashy", "Skan")] == [0, 0, 3]
    assert ("Skan", "Suri") not in grid["cells"]
    assert render_matchup_grid(grid).getvalue().startswith(b"\x89PNG")


def test_loss_exempt_match_is_not_charged_to_the_losers() -> None:
    m = _match("M-20261229-DBAA5D", "2026-12-29 01:00:00", [("Skan", 2, 0)], [("Ashy", 1, 0)])
    cells = calculate_matchup_grid([m])["cells"]
    assert cells[("Skan", "Ashy")] == [1, 0, 0]
    assert ("Ashy", "Skan") not in cells
    assert [r["player"] for r in calculate_clutch([m])["unranked"]] == ["Skan"]


def test_clutch_counts_only_one_goal_matches() -> None:
    matches = _month(count=5)
    matches.append(_match("BIG", "2026-12-20 01:00:00", [("Ashy", 5, 0), ("Annie", 0, 0)], [("Skan", 0, 0), ("Suri", 0, 0)], (5, 0)))
    clutch = calculate_clutch(matches)
    assert (clutch["matches"], clutch["total_matches"]) == (5, 6)
    assert clutch["ranked"][0]["player"] == "Skan" and clutch["ranked"][0]["win_rate"] == 100.0
    assert "5 of 6 matches" in build_clutch_embed(clutch).footer.text


def test_race_accumulates_by_day_and_renders() -> None:
    race = calculate_race(_month(count=3), "2026-12")
    assert [d["totals"]["Skan"] for d in race["days"]] == [(2, 0), (4, 0), (6, 0)]
    assert calculate_race(_month(count=3), "2026-10") is None
    for stat in ("both", "goals", "assists"):
        assert render_race_gif(race, stat).getvalue().startswith(b"GIF")


def test_awards_pick_winners_ties_and_voted_excuse() -> None:
    excuses = [
        {"created_at": "2026-12-02T01:00:00", "votes": [1, 2], "user_name": "Ashy", "text": "lag"},
        {"created_at": "2026-12-03T01:00:00", "votes": [], "user_name": "Skan", "text": "sun"},
    ]
    data = calculate_awards(_month(), excuses, "2026-12")
    awards = {a["title"]: a for a in data["awards"]}
    assert awards["Golden Boot"]["winners"] == ["Skan"]
    assert awards["Best Playmaker"]["winners"] == ["Suri"]
    assert awards["Best Duo"]["winners"] == ["Skan", "Suri"]
    assert awards["Best Defence"]["winners"] == ["Skan", "Suri"]
    assert awards["Worst Excuse"]["winners"] == ["Ashy"]
    assert len(build_awards_embed(data).fields) == len(data["awards"])
    assert render_slideshow_gif(*awards_slides(data)).getvalue().startswith(b"GIF")


def test_awards_skip_the_excuse_nobody_voted_for() -> None:
    excuses = [{"created_at": "2026-12-02T01:00:00", "votes": [], "user_name": "Ashy", "text": "lag"}]
    assert "Worst Excuse" not in [a["title"] for a in calculate_awards(_month(), excuses, "2026-12")["awards"]]
    assert calculate_awards(_month(), excuses, "2026-10") is None


def test_year_review_covers_only_that_year() -> None:
    matches = _month(count=4) + _month(prefix="2027-01", count=1)
    review = calculate_year_review(matches, [], 2026, now=datetime(2027, 1, 2))
    assert (review["matches"], review["goals"], review["so_far"]) == (4, 12, False)
    assert review["champions"][0]["label"] == "December 2026"
    assert review["top_scorer"] == {"players": ["Skan"], "value": 8}
    assert "Year in Review" in build_year_embed(review).title
    assert render_slideshow_gif(*year_slides(review)).getvalue().startswith(b"GIF")
    assert calculate_year_review(matches, [], 2025) is None


def test_session_past_midnight_is_one_night() -> None:
    matches = [
        _match("A", "2026-12-01 23:30:00", [("Skan", 1, 0)], [("Ashy", 0, 0)]),
        _match("B", "2026-12-02 00:30:00", [("Skan", 1, 0)], [("Ashy", 0, 0)]),
    ]
    review = calculate_year_review(matches, [], 2026, now=datetime(2027, 1, 2))
    assert review["nights"] == 1 and review["busiest_night"]["matches"] == 2


def test_added_players_and_nicknames_are_saved(tmp_path: Path) -> None:
    assert add_player(tmp_path, "  Rahul ") == "Rahul"
    add_alias(tmp_path, check_alias("xX_RahulGG", "rahul", []))
    assert canonicalize_player_name("xx_rahulgg") == "Rahul"
    assert "Rahul" in registered_players()

    load_roster(tmp_path / "elsewhere")
    assert canonicalize_player_name("xX_RahulGG") == "xX_RahulGG"
    load_roster(tmp_path)
    assert canonicalize_player_name("xX_RahulGG") == "Rahul"

    assert remove_alias(tmp_path, "xX_RahulGG") == "Rahul"
    assert canonicalize_player_name("xX_RahulGG") == "xX_RahulGG"


def test_an_exact_nickname_beats_the_name_guessing(tmp_path: Path) -> None:
    assert canonicalize_player_name("Surinder") == "Suri"
    add_player(tmp_path, "Surinder")
    assert canonicalize_player_name("Surinder") == "Surinder"


@pytest.mark.parametrize("name", ["Skan", "lillym", "Tom and Jerry", "home", "a", "!!", "Bo,b"])
def test_add_player_rejects_taken_and_unusable_names(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError):
        add_player(tmp_path, name)


def test_alias_refuses_builtins_unknown_targets_and_two_people_in_one_match(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        check_alias("suribg", "Skan", [])
    with pytest.raises(ValueError):
        check_alias("Newbie", "Nobody", [])
    both = [_match("M1", "2026-12-01 01:00:00", [("Ghost", 1, 0)], [("Skan", 0, 0)])]
    with pytest.raises(ValueError, match="both played"):
        check_alias("Ghost", "Skan", both)


async def test_alias_merges_saved_matches_after_a_backup(tmp_path: Path) -> None:
    manager = ExcelManager(tmp_path / "matches.xlsx")
    await manager.save_match(_match("M1", "2026-12-01 01:00:00", [("GhostGG", 3, 0)], [("Ashy", 0, 0)]))

    reply = await apply_alias(manager, "GhostGG", "Skan")

    assert "Moved 1 saved match" in reply
    assert list((tmp_path / "backups" / "before_alias").glob("*.xlsx"))
    saved = (await manager.get_all_matches())[0]
    assert saved.player_stats[0].player == "Skan"
    assert "GhostGG" not in [r["player"] for r in await manager.get_leaderboard_from_sheet()]


def _bot(manager: ExcelManager):
    bot = MagicMock()
    bot.excel_manager = manager
    bot.bot_config.allowed_channel_id = 1
    channel = MagicMock()
    channel.send = AsyncMock()
    return bot, channel


async def test_awards_and_review_post_once_and_only_when_due(tmp_path: Path, monkeypatch) -> None:
    manager = ExcelManager(tmp_path / "matches.xlsx")
    for m in _month(prefix="2026-11", count=2) + _month(count=2):
        m.match_id = f"{m.date[:7]}-{m.match_id}"
        await manager.save_match(m)
    bot, channel = _bot(manager)
    monkeypatch.setattr("insight_commands._announcement_channel", AsyncMock(return_value=channel))

    # Still December: November ended before the feature existed, and the year isn't over
    assert not await announce_awards_if_due(bot, datetime(2026, 12, 30))
    assert not await announce_year_review_if_due(bot, datetime(2026, 12, 30))

    new_year = datetime(2027, 1, 1, 0, 30)
    assert await announce_awards_if_due(bot, new_year)
    assert await announce_year_review_if_due(bot, new_year)
    assert not await announce_awards_if_due(bot, new_year)
    assert not await announce_year_review_if_due(bot, new_year)
    assert channel.send.await_count == 2
