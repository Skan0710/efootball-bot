"""Regression tests for leaderboard rebuilds, save and announcement guards, and /backup."""

import asyncio
import threading
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import ai_pundit
import commands_handler
from bot import EFootballBot
from commands_handler import MatchPreviewView
from config import BotConfig
from excel_manager import ExcelManager
from models import MatchRecord, MatchResult, OCRPlayerCandidate, PlayerStat


@pytest.fixture
def config(tmp_path: Path) -> BotConfig:
    return BotConfig(
        discord_token="fake_token",
        guild_id=1,
        workbook_path=tmp_path / "wb.xlsx",
        allowed_channel_id=2,
        admin_role_id=3,
    )


def _match(match_id: str, names: list[str], date: str = "2026-12-01 10:00:00") -> MatchRecord:
    return MatchRecord(
        match_id=match_id,
        date=date,
        result=MatchResult.HOME_WIN,
        submitted_by="tester",
        screenshot_ref="",
        notes="Score: Home 2 - 0 Away",
        player_stats=[
            PlayerStat(player=n, goals=1, assists=0, result=MatchResult.WIN if i < 2 else MatchResult.LOSS)
            for i, n in enumerate(names)
        ],
    )


def _interaction(admin: bool = True) -> MagicMock:
    inter = MagicMock(spec=discord.Interaction)
    inter.guild_id = 1
    inter.channel_id = 2
    inter.guild = MagicMock()
    inter.guild.get_channel.return_value = None
    inter.client = None
    inter.user = MagicMock(spec=discord.Member)
    inter.user.id = 10
    inter.user.name = "tester"
    inter.user.display_name = "tester"
    inter.user.guild_permissions.administrator = admin
    inter.user.roles = []
    inter.response = AsyncMock()
    inter.followup = AsyncMock()
    return inter


async def test_renamed_and_deleted_players_leave_no_ghosts(tmp_path: Path) -> None:
    manager = ExcelManager(tmp_path / "wb.xlsx")
    await manager.save_match(_match("M1", ["Skan", "Suri", "Typo", "Annie"]))

    await manager.update_match(_match("M1", ["Skan", "Suri", "Ashy", "Annie"]))
    players = {r["player"] for r in await manager.get_leaderboard_from_sheet()}
    assert players == {"Skan", "Suri", "Ashy", "Annie"}

    await manager.delete_match("M1")
    assert await manager.get_leaderboard_from_sheet() == []


async def test_double_click_on_confirm_saves_one_match(tmp_path: Path) -> None:
    manager = ExcelManager(tmp_path / "wb.xlsx")
    view = MatchPreviewView(
        submitting_user_id=10,
        candidates=[OCRPlayerCandidate(player=n, goals=1, assists=0) for n in ("Skan", "Suri")],
        away_candidates=[OCRPlayerCandidate(player=n, goals=0, assists=0) for n in ("Ashy", "Annie")],
        result=MatchResult.HOME_WIN,
        excel_manager=manager,
        image_hash="",
    )

    async def _slow_defer(*args: object, **kwargs: object) -> None:
        await asyncio.sleep(0.05)

    first, second = _interaction(), _interaction()
    first.response.defer.side_effect = _slow_defer
    await asyncio.gather(view.confirm_button.callback(first), view.confirm_button.callback(second))

    assert len(await manager.get_all_matches()) == 1
    assert "already being saved" in second.response.send_message.call_args.args[0]


async def test_concurrent_potw_checks_announce_once(config: BotConfig) -> None:
    bot = EFootballBot(config)
    last_week = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    await bot.excel_manager.save_match(_match("M1", ["Skan", "Suri", "Ashy", "Annie"], date=last_week))

    async def _slow_send(*args: object, **kwargs: object) -> None:
        await asyncio.sleep(0.05)

    channel = MagicMock(spec=discord.TextChannel)
    channel.send = AsyncMock(side_effect=_slow_send)
    bot.get_channel = MagicMock(return_value=channel)

    results = await asyncio.gather(bot.check_and_announce_potw(), bot.check_and_announce_potw())

    assert sorted(results) == [False, True]
    channel.send.assert_awaited_once()


async def test_predict_reports_save_errors(config: BotConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    from engagement import KickoffStore

    bot = EFootballBot(config)
    KickoffStore(config.workbook_path.parent).start(["Skan", "Suri"], ["Ashy", "Annie"], 10, 1, "Admin")
    monkeypatch.setattr(commands_handler.PREDICTIONS_MANAGER, "set_prediction", MagicMock(side_effect=OSError("disk full")))
    inter = _interaction()

    await bot.tree.get_command("predict").callback(inter, MagicMock(value="Home Win"), None)

    assert "disk full" in inter.response.send_message.call_args.args[0]


async def test_backup_sends_workbook_to_admin_only(config: BotConfig) -> None:
    bot = EFootballBot(config)
    command = bot.tree.get_command("backup")

    outsider = _interaction(admin=False)
    await command.callback(outsider)
    outsider.followup.send.assert_not_called()
    assert "administrators" in outsider.response.send_message.call_args.args[0]

    admin = _interaction()
    await command.callback(admin)
    kwargs = admin.followup.send.call_args.kwargs
    assert kwargs["ephemeral"] is True
    assert kwargs["file"].filename.endswith(".xlsx")
    assert kwargs["file"].fp.read() == config.workbook_path.read_bytes()


async def test_pundit_request_runs_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    threads: list[threading.Thread] = []

    def _create(**kwargs: object) -> MagicMock:
        threads.append(threading.current_thread())
        response = MagicMock()
        response.choices[0].message.content = '{"drury": "a", "keane": "b", "locker_room": "c"}'
        return response

    client = MagicMock()
    client.chat.completions.create.side_effect = _create
    monkeypatch.setattr(ai_pundit, "Groq", MagicMock(return_value=client))
    monkeypatch.setattr(ai_pundit, "PUNDIT_CACHE", {})

    review = await ai_pundit.generate_pundit_review(
        _match("M9", ["Skan", "Suri", "Ashy", "Annie"]), scoreline="2 - 0", api_key="test-key"
    )

    assert review.is_ai_generated
    assert threads and threads[0] is not threading.main_thread()


async def test_edit_stats_changes_reach_the_saved_score(tmp_path: Path) -> None:
    from commands_handler import EditStatsModal
    from stats import extract_match_scores

    manager = ExcelManager(tmp_path / "wb.xlsx")
    view = MatchPreviewView(
        submitting_user_id=10,
        candidates=[OCRPlayerCandidate(player=n, goals=1, assists=0) for n in ("Skan", "Suri")],
        away_candidates=[OCRPlayerCandidate(player=n, goals=0, assists=0) for n in ("Ashy", "Annie")],
        result=MatchResult.HOME_WIN,
        excel_manager=manager,
        image_hash="",
        home_score=2,
        away_score=0,
        notes="Score: Home 2 - 0 Away (Home Win)",
    )
    modal = EditStatsModal(parent_view=view)
    modal.home_stats_input._value = "Skan, 0, 0\nSuri, 1, 0"
    modal.away_stats_input._value = "Ashy, 2, 1\nAnnie, 1, 0"
    modal.scores_input._value = "1, 3"
    modal.teams_input._value = "Home, Away"
    modal.result_input._value = ""
    await modal.on_submit(_interaction())

    await view.confirm_button.callback(_interaction())

    saved = (await manager.get_all_matches())[0]
    assert saved.result == MatchResult.AWAY_WIN
    assert extract_match_scores(saved) == (1, 3)


async def test_non_admin_cannot_probe_delete_password(config: BotConfig) -> None:
    bot = EFootballBot(config)
    outsider = _interaction(admin=False)
    await bot.tree.get_command("delete-all").callback(outsider, "wrong-guess")
    assert "permission" in outsider.response.send_message.call_args.args[0]
