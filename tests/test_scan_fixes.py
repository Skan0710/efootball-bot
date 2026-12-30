"""Regression tests for the bugs found in the code scan."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import openpyxl
import pytest
from PIL import Image

import commands_handler
from ai_pundit import generate_pundit_review
from bot import EFootballBot
from commands_handler import (
    DeleteConfirmView,
    EditSavedMatchModal,
    EditStatsModal,
    MatchPreviewView,
    auto_match_from_player_lines,
)
from config import BotConfig
from excel_manager import ExcelManager
from models import MatchRecord, MatchResult, OCRPlayerCandidate, PlayerStat
from predictions_manager import PredictionsManager
from stats import extract_match_scores
from visuals import render_match_summary_card, render_tierlist_card


def _match(match_id: str, result: MatchResult = MatchResult.HOME_WIN, date: str = "2026-11-12 10:00:00") -> MatchRecord:
    draw = result == MatchResult.DRAW
    win = MatchResult.DRAW if draw else MatchResult.WIN
    loss = MatchResult.DRAW if draw else MatchResult.LOSS
    goals = (1, 0, 1, 0) if draw else (2, 0, 1, 0)
    return MatchRecord(
        match_id=match_id,
        date=date,
        result=result,
        submitted_by="tester",
        notes=f"Score: Skan & Suri {goals[0]} - {goals[2]} Ashy & Annie ({result.value})",
        player_stats=[
            PlayerStat("Skan", goals[0], 0, win),
            PlayerStat("Suri", goals[1], 1, win),
            PlayerStat("Ashy", goals[2], 0, loss),
            PlayerStat("Annie", goals[3], 0, loss),
        ],
    )


def _config(tmp_path: Path) -> BotConfig:
    return BotConfig(discord_token="t", guild_id=1, workbook_path=tmp_path / "wb.xlsx", allowed_channel_id=2)


def _inter(channel_id: int = 2) -> MagicMock:
    inter = MagicMock(spec=discord.Interaction)
    inter.guild_id, inter.channel_id = 1, channel_id
    inter.guild = None
    inter.client = None
    inter.user = MagicMock(spec=discord.Member)
    inter.user.id = 10
    inter.user.name = inter.user.display_name = "tester"
    inter.response = AsyncMock()
    inter.followup = AsyncMock()
    return inter


def _as_shown(modal: discord.ui.Modal) -> discord.ui.Modal:
    """Fills each field with its prefilled text: Discord submits every field, edited or not."""
    for field in modal.children:
        field._value = field.default
    return modal


def _said(inter: MagicMock) -> str:
    return inter.response.send_message.call_args.args[0]


def _preview(tmp_path: Path, home=("Skan", "Suri"), away=("Ashy", "Annie"), **kwargs) -> MatchPreviewView:
    options = dict(
        result=MatchResult.HOME_WIN,
        home_team=" & ".join(home),
        away_team=" & ".join(away),
        home_score=2,
        away_score=1,
    )
    options.update(kwargs)
    return MatchPreviewView(
        submitting_user_id=10,
        candidates=[OCRPlayerCandidate(n, 1, 0) for n in home],
        away_candidates=[OCRPlayerCandidate(n, g, 0) for n, g in zip(away, (1, 0))],
        excel_manager=ExcelManager(tmp_path / "wb.xlsx"),
        image_hash="",
        **options,
    )


# --- storage ---------------------------------------------------------------


async def test_career_totals_are_never_copied_into_a_match(tmp_path: Path) -> None:
    manager = ExcelManager(tmp_path / "wb.xlsx")
    await manager.save_match(_match("M1"))
    await manager.save_match(_match("M2"))
    wb = openpyxl.load_workbook(manager.workbook_path)
    wb["Matches"].cell(row=3, column=7, value="[{broken")
    wb.save(manager.workbook_path)

    ExcelManager(manager.workbook_path)  # startup recalculates every sheet

    wb = openpyxl.load_workbook(manager.workbook_path)
    assert wb["Matches"].cell(row=3, column=7).value == "[{broken"


async def test_a_failed_write_leaves_the_workbook_intact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = ExcelManager(tmp_path / "wb.xlsx")
    await manager.save_match(_match("M1"))
    before = manager.workbook_path.read_bytes()

    def _die(self, filename):
        Path(filename).write_bytes(b"half a file")
        raise OSError("disk full")

    monkeypatch.setattr(openpyxl.Workbook, "save", _die)
    with pytest.raises(OSError):
        manager._sync_update_match(_match("M1"))

    assert manager.workbook_path.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))


async def test_quick_backups_do_not_overwrite_each_other(tmp_path: Path) -> None:
    manager = ExcelManager(tmp_path / "wb.xlsx")
    assert manager.create_backup() != manager.create_backup()


def test_unreadable_predictions_file_is_kept(tmp_path: Path) -> None:
    store = tmp_path / "predictions.json"
    store.write_text("{not json", encoding="utf-8")
    PredictionsManager(store).set_prediction(1, "a", "Home Win")

    kept = list(tmp_path.glob("predictions.corrupt-*.json"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{not json"


# --- duplicate players -----------------------------------------------------


def test_typed_match_rejects_a_player_listed_twice() -> None:
    with pytest.raises(ValueError, match="more than once"):
        auto_match_from_player_lines("Skan, 1, 0\nSuri, 0, 0", "skanrocky, 1, 0\nAnnie, 0, 0", "again")


async def test_preview_with_a_repeated_player_is_not_saved(tmp_path: Path) -> None:
    view = _preview(tmp_path, away=("Skan", "Annie"))
    click = _inter()
    await view.confirm_button.callback(click)

    assert "more than once" in _said(click)
    assert await view.excel_manager.get_all_matches() == []


# --- edit forms -------------------------------------------------------------


async def test_rejected_edit_changes_nothing(tmp_path: Path) -> None:
    view = _preview(tmp_path)
    modal = _as_shown(EditStatsModal(view))
    modal.scores_input._value = "9, 9"
    modal.teams_input._value = "New, Names"
    modal.result_input._value = "Nonsense"
    await modal.on_submit(_inter())

    assert (view.home_score, view.away_score, view.home_team) == (2, 1, "Skan & Suri")


async def test_unreadable_score_is_reported(tmp_path: Path) -> None:
    view = _preview(tmp_path)
    modal = _as_shown(EditStatsModal(view))
    modal.scores_input._value = "three, one"
    submit = _inter()
    await modal.on_submit(submit)

    assert "Invalid score" in _said(submit)


async def test_edit_after_save_is_refused(tmp_path: Path) -> None:
    view = _preview(tmp_path)
    modal = _as_shown(EditStatsModal(view))
    view._saving = True
    submit = _inter()
    await modal.on_submit(submit)

    assert "already being saved" in _said(submit)


async def test_editing_only_goals_moves_score_result_and_names(tmp_path: Path) -> None:
    view = _preview(tmp_path)
    modal = _as_shown(EditStatsModal(view))
    modal.away_stats_input._value = "Lilly, 3, 0\nAnnie, 1, 0"
    await modal.on_submit(_inter())

    assert (view.home_score, view.away_score) == (2, 4)
    assert view.result == MatchResult.AWAY_WIN
    assert view.away_team == "Lilly & Annie"


async def test_cleared_score_and_added_side_are_filled_in(tmp_path: Path) -> None:
    view = _preview(tmp_path, away=(), away_team="Away", away_score=0)
    modal = _as_shown(EditStatsModal(view))
    modal.away_stats_input._value = "Ashy, 3, 0\nAnnie, 1, 0"
    modal.scores_input._value = ""
    await modal.on_submit(_inter())

    assert (view.home_score, view.away_score, view.result) == (2, 4, MatchResult.AWAY_WIN)
    assert view.away_team == "Ashy & Annie"


async def test_hand_entered_score_survives_a_goal_edit(tmp_path: Path) -> None:
    view = _preview(tmp_path, home_score=5)  # not the sum of the home goals
    modal = _as_shown(EditStatsModal(view))
    modal.home_stats_input._value = "Skan, 1, 1\nSuri, 1, 1"
    await modal.on_submit(_inter())

    assert (view.home_score, view.away_score, view.result) == (5, 1, MatchResult.HOME_WIN)


async def test_saved_match_edit_follows_goals_and_keeps_penalty_winner(tmp_path: Path) -> None:
    manager = ExcelManager(tmp_path / "wb.xlsx")
    await manager.save_match(_match("M1"))
    modal = _as_shown(EditSavedMatchModal(await manager.get_match("M1"), manager))
    modal.away_stats_input._value = "Ashy, 4, 0\nAnnie, 0, 0"
    await modal.on_submit(_inter())

    edited = await manager.get_match("M1")
    assert extract_match_scores(edited) == (2, 4) and edited.result == MatchResult.AWAY_WIN

    # A level score keeps the winner on record: that's how penalties are stored
    modal = _as_shown(EditSavedMatchModal(edited, manager))
    modal.home_stats_input._value = "Skan, 4, 0\nSuri, 0, 0"
    await modal.on_submit(_inter())

    level = await manager.get_match("M1")
    assert extract_match_scores(level) == (4, 4) and level.result == MatchResult.AWAY_WIN


async def test_locked_workbook_gets_a_reply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = ExcelManager(tmp_path / "wb.xlsx")
    monkeypatch.setattr(manager, "delete_match", AsyncMock(side_effect=PermissionError))
    view = DeleteConfirmView(submitting_user_id=10, match_id="M1", excel_manager=manager)
    click = _inter()
    await view.confirm_delete.callback(click)

    assert "nothing was deleted" in click.followup.send.call_args.args[0]


# --- commands ---------------------------------------------------------------


@pytest.mark.parametrize(
    "name, args",
    [
        ("squad", ()),
        ("totw", ()),
        ("duo-card", ("Skan", "Suri")),
        ("rivalry", ("Skan", "Suri")),
        ("predict", (MagicMock(value="Home Win"), None)),
        ("predictions-leaderboard", ()),
    ],
)
async def test_commands_respect_the_allowed_channel(tmp_path: Path, name: str, args: tuple) -> None:
    bot = EFootballBot(_config(tmp_path))
    inter = _inter(channel_id=999)
    await bot.tree.get_command(name).callback(inter, *args)

    assert "restricted to <#2>" in _said(inter)


@pytest.mark.parametrize("score, complaint", [("lots", "couldn't read"), ("1-3", "doesn't fit")])
async def test_predict_refuses_a_bad_score(tmp_path: Path, score: str, complaint: str) -> None:
    from engagement import KickoffStore

    bot = EFootballBot(_config(tmp_path))
    KickoffStore(tmp_path).start(["Skan", "Suri"], ["Ashy", "Annie"], 10, 1, "Admin")
    inter = _inter()
    await bot.tree.get_command("predict").callback(inter, MagicMock(value="Home Win"), score)

    assert complaint in _said(inter)


async def test_recap_of_a_long_session_shows_the_latest_matches(tmp_path: Path) -> None:
    bot = EFootballBot(_config(tmp_path))
    for n in range(10):
        record = _match(f"M{n}", date=f"2026-11-12 10:0{n}:00")
        record.player_stats[0].goals = n + 2
        record.notes = f"Score: Skan & Suri {n + 2} - 1 Ashy & Annie (Home Win)"
        await bot.excel_manager.save_match(record)
    inter = _inter()
    await bot.tree.get_command("recap").callback(inter, None)

    results = inter.followup.send.call_args.kwargs["embed"].fields[-1].value
    assert results.startswith("1. **Skan & Suri** 11 - 1")
    assert " 2 - 1 " not in results


def test_file_slug_has_no_spaces() -> None:
    assert commands_handler._file_slug("Big Sam") == "BigSam"
    assert commands_handler._file_slug("Suri") == "Suri"


async def test_pundit_review_is_redone_after_an_edit() -> None:
    record = _match("M-PUNDIT-EDIT")
    first = await generate_pundit_review(record, scoreline="2 - 1", api_key=None)
    assert await generate_pundit_review(record, scoreline="2 - 1", api_key=None) is first
    assert await generate_pundit_review(record, scoreline="5 - 1", api_key=None) is not first


# --- images -----------------------------------------------------------------


def test_drawn_match_banner_shows_both_sides() -> None:
    record = _match("M1", MatchResult.DRAW)
    banner = Image.open(render_match_summary_card(record, "Skan & Suri", "Ashy & Annie", 1, 1, MatchResult.DRAW))
    left = banner.convert("RGB").crop((40, 170, 300, 300))
    assert len(left.getcolors(maxcolors=100000)) > 1


def test_tier_list_widens_for_a_crowded_tier() -> None:
    members = [{"player": f"P{i}", "ovr": 80} for i in range(9)]
    crowded = Image.open(render_tierlist_card({"A": members}))
    assert crowded.width > 780
    assert Image.open(render_tierlist_card({"A": members[:6]})).width == 780
