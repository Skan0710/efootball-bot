"""Tests for kickoff predictions, seasons, excuses, goal of the week, on this day, Wrapped, ask and card art."""

import io
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from PIL import Image

import commands_handler
import engagement
import engagement_commands
from bot import EFootballBot
from config import BotConfig
from engagement import (
    ExcuseStore,
    GoalStore,
    KickoffStore,
    SeasonStore,
    build_stats_context,
    calculate_season_wrapped,
    find_on_this_day,
    resolve_kickoff,
    week_key,
)
from models import MatchRecord, MatchResult, PlayerStat
from predictions_manager import PredictionsManager

W, L, D = MatchResult.WIN, MatchResult.LOSS, MatchResult.DRAW


def _match(match_id: str, date: str, home: list, away: list, result: MatchResult, hs: int, a_s: int) -> MatchRecord:
    """home/away: [(name, goals, assists)]; home players listed first, as the bot saves them."""
    h_res, a_res = {MatchResult.HOME_WIN: (W, L), MatchResult.AWAY_WIN: (L, W)}.get(result, (D, D))
    return MatchRecord(
        match_id=match_id,
        date=date,
        result=result,
        submitted_by="t",
        notes=f"Score: Home {hs} - {a_s} Away ({result.value})",
        player_stats=[PlayerStat(player=n, goals=g, assists=a, result=h_res) for n, g, a in home]
        + [PlayerStat(player=n, goals=g, assists=a, result=a_res) for n, g, a in away],
    )


@pytest.fixture
def config(tmp_path: Path) -> BotConfig:
    return BotConfig(discord_token="t", guild_id=1, workbook_path=tmp_path / "wb.xlsx", allowed_channel_id=2)


def _inter(user_id: int = 10, admin: bool = False) -> MagicMock:
    inter = MagicMock(spec=discord.Interaction)
    inter.guild_id, inter.channel_id = 1, 2
    inter.guild = MagicMock()
    inter.guild.filesize_limit = 10 * 1024 * 1024
    inter.user = MagicMock(spec=discord.Member)
    inter.user.id = user_id
    inter.user.display_name = inter.user.name = f"user{user_id}"
    inter.user.guild_permissions.administrator = admin
    inter.user.roles = []
    inter.response = AsyncMock()
    inter.followup = AsyncMock()
    return inter


# --- Kickoff ---------------------------------------------------------------


def test_kickoff_scores_from_kickoff_point_of_view(tmp_path: Path) -> None:
    preds = PredictionsManager(tmp_path / "p.json")
    KickoffStore(tmp_path).start(["Skan", "Suri"], ["Ashy", "Annie"], 10, 1, "Admin")
    preds.set_prediction(1, "Right", "Home Win", "3-1")
    preds.set_prediction(2, "Wrong", "Away Win", None)

    # The screenshot put the kickoff's Home team on the Away side; Skan & Suri still won 3-1
    m = _match("M1", "2026-12-12 21:00:00", [("Ashy", 1, 0), ("Annie", 0, 0)], [("Skan", 2, 1), ("Suri", 1, 0)],
               MatchResult.AWAY_WIN, 1, 3)
    result = resolve_kickoff(tmp_path, preds, m, 1, 3)

    assert result["outcome"] == "Home Win" and result["score"] == "3-1"
    assert [(w["user_name"], w["points"]) for w in result["winners"]] == [("Right", 4)]
    assert KickoffStore(tmp_path).get() is None


def test_kickoff_ignores_a_different_match(tmp_path: Path) -> None:
    preds = PredictionsManager(tmp_path / "p.json")
    KickoffStore(tmp_path).start(["Skan", "Suri"], ["Ashy", "Annie"], 10, 1, "Admin")
    preds.set_prediction(1, "Someone", "Home Win", None)
    other = _match("M2", "2026-12-12 21:00:00", [("Jonny", 1, 0), ("Lilly", 0, 0)], [("Azlan", 0, 0), ("Roshan", 0, 0)],
                   MatchResult.HOME_WIN, 1, 0)

    assert resolve_kickoff(tmp_path, preds, other, 1, 0) is None
    assert KickoffStore(tmp_path).get() is not None
    assert len(preds.get_all_pending()) == 1


async def test_predict_closed_without_or_after_kickoff(config: BotConfig) -> None:
    bot = EFootballBot(config)
    predict = bot.tree.get_command("predict").callback
    choice = MagicMock(value="Home Win")

    inter = _inter()
    await predict(inter, choice, None)
    assert "No match is open" in inter.response.send_message.call_args.args[0]

    store = KickoffStore(config.workbook_path.parent)
    store.start(["Skan", "Suri"], ["Ashy", "Annie"], 10, 1, "Admin", now=datetime.now() - timedelta(minutes=30))
    inter = _inter()
    await predict(inter, choice, None)
    assert "closed" in inter.response.send_message.call_args.args[0]
    assert commands_handler.PREDICTIONS_MANAGER.get_all_pending() == []


async def test_kickoff_command_opens_window_and_buttons_record_picks(config: BotConfig) -> None:
    bot = EFootballBot(config)
    inter = _inter(user_id=1)
    await bot.tree.get_command("kickoff").callback(inter, "Skan, Suri", "Ashy, Annie", 10)

    kwargs = inter.followup.send.call_args.kwargs
    view = kwargs["view"]
    assert "Kickoff" in kwargs["embed"].title
    assert KickoffStore(config.workbook_path.parent).get()["home"] == ["Skan", "Suri"]

    voter = _inter(user_id=7)
    await view.home_button.callback(voter)
    pending = commands_handler.PREDICTIONS_MANAGER.get_all_pending()
    assert [(p["user_id"], p["outcome"]) for p in pending] == [(7, "Home Win")]

    # Someone else can't replace a running kickoff
    other = _inter(user_id=99)
    await bot.tree.get_command("kickoff").callback(other, "Jonny, Lilly", "Azlan, Roshan", 10)
    assert "already running" in other.response.send_message.call_args.args[0]


async def test_kickoff_rejects_bad_teams(config: BotConfig) -> None:
    bot = EFootballBot(config)
    for home, away, expected in (("Skan", "Ashy, Annie", "at least 2"), ("Skan, Suri", "Ashy, Annie, Jonny", "same size"),
                                 ("Skan, Suri", "Suri, Annie", "both teams")):
        inter = _inter()
        await bot.tree.get_command("kickoff").callback(inter, home, away, 10)
        assert expected in inter.response.send_message.call_args.args[0]


# --- Seasons ---------------------------------------------------------------


async def test_season_champion_crowned_once_with_animated_card(config: BotConfig) -> None:
    bot = EFootballBot(config)
    now = datetime(2026, 12, 2, 12, 0)
    for i in range(3):
        await bot.excel_manager.save_match(_match(f"M{i}", f"2026-11-1{i} 20:00:00", [("Suri", 3, 1), ("Skan", 1, 0)],
                                                  [("Ashy", 0, 1), ("Annie", 1, 0)], MatchResult.HOME_WIN, 4, 1))
    channel = MagicMock(spec=discord.TextChannel)
    channel.send = AsyncMock()
    bot.get_channel = MagicMock(return_value=channel)

    assert await engagement_commands.announce_season_if_due(bot, now) is True
    assert await engagement_commands.announce_season_if_due(bot, now) is False
    channel.send.assert_awaited_once()
    kwargs = channel.send.call_args.kwargs
    assert "Suri" in kwargs["embed"].title
    assert kwargs["file"].filename.endswith(".gif")
    stored = SeasonStore(config.workbook_path.parent).get_champion("2026-11")
    assert stored["player"] == "Suri" and stored["card"]["card_type"] == "CHAMPION"


async def test_champion_is_saved_even_before_channel_is_set(tmp_path: Path) -> None:
    config = BotConfig(discord_token="t", guild_id=1, workbook_path=tmp_path / "wb.xlsx")
    bot = EFootballBot(config)
    await bot.excel_manager.save_match(_match("M1", "2026-11-10 20:00:00", [("Suri", 3, 1), ("Skan", 1, 0)],
                                              [("Ashy", 0, 1), ("Annie", 1, 0)], MatchResult.HOME_WIN, 4, 1))
    assert await engagement_commands.announce_season_if_due(bot, datetime(2026, 12, 2)) is False
    assert SeasonStore(tmp_path).get_champion("2026-11")["player"] == "Suri"


# --- Excuses and goals -----------------------------------------------------


def test_excuse_votes_one_per_match_and_not_own(tmp_path: Path) -> None:
    store = ExcuseStore(tmp_path)
    a = store.add("M1", 1, "Ashy", "Lag spike")
    b = store.add("M1", 2, "Annie", "Battery died")
    assert store.vote(a["id"], 1)[0] is False
    assert store.vote(a["id"], 3)[0] is True
    assert store.vote(b["id"], 3)[0] is True
    votes = {e["user_name"]: len(e["votes"]) for e in store.for_match("M1")}
    assert votes == {"Ashy": 0, "Annie": 1}

    store.add("M1", 1, "Ashy", "Konami script")
    assert [e["text"] for e in store.for_match("M1") if e["user_id"] == 1] == ["Konami script"]


def test_goal_entries_limit_votes_and_winner(tmp_path: Path) -> None:
    store = GoalStore(tmp_path)
    now = datetime(2026, 12, 9, 20, 0)
    entries = [store.add(1, "Skan", f"https://x/{i}", now=now) for i in range(3)]
    with pytest.raises(ValueError):
        store.add(1, "Skan", "https://x/4", now=now)
    other = store.add(2, "Suri", "https://x/s", now=now)
    assert store.vote(other["id"], 2)[0] is False
    store.vote(entries[0]["id"], 5)
    store.vote(other["id"], 5)
    store.vote(other["id"], 6)
    assert store.winner(week_key(now))["id"] == other["id"]
    assert len(store.for_week(week_key(now))[0]["votes"]) == 0


async def test_goal_submit_rejects_non_video(config: BotConfig) -> None:
    bot = EFootballBot(config)
    clip = MagicMock(spec=discord.Attachment)
    clip.content_type, clip.size = "image/png", 1000
    inter = _inter()
    await bot.tree.get_command("goal-submit").callback(inter, clip, None, None)
    assert "video or GIF" in inter.response.send_message.call_args.args[0]


# --- On this day, Wrapped, ask ---------------------------------------------


def test_on_this_day_picks_best_earlier_performance() -> None:
    matches = [
        _match("M1", "2026-11-12 20:00:00", [("Skan", 5, 1), ("Suri", 0, 2)], [("Ashy", 1, 0), ("Annie", 0, 0)],
               MatchResult.HOME_WIN, 5, 1),
        _match("M2", "2026-12-12 20:00:00", [("Suri", 9, 0), ("Skan", 0, 0)], [("Ashy", 0, 0), ("Annie", 0, 0)],
               MatchResult.HOME_WIN, 9, 0),
    ]
    moment = find_on_this_day(matches, today=datetime(2026, 12, 12, 19, 0))
    assert moment["player"] == "Skan" and "1 month ago" in moment["text"]
    assert find_on_this_day(matches, today=datetime(2026, 12, 13)) is None


def test_season_wrapped_partner_nemesis_and_best_match() -> None:
    matches = [
        _match("M1", "2026-11-03 20:00:00", [("Skan", 2, 0), ("Suri", 1, 1)], [("Ashy", 0, 0), ("Annie", 0, 0)],
               MatchResult.HOME_WIN, 3, 0),
        _match("M2", "2026-11-04 20:00:00", [("Skan", 4, 1), ("Suri", 0, 0)], [("Ashy", 1, 0), ("Annie", 0, 0)],
               MatchResult.HOME_WIN, 4, 1),
        _match("M3", "2026-11-05 20:00:00", [("Skan", 0, 0), ("Annie", 0, 0)], [("Ashy", 2, 0), ("Suri", 0, 1)],
               MatchResult.AWAY_WIN, 0, 2),
        _match("M4", "2026-10-05 20:00:00", [("Skan", 9, 9), ("Annie", 0, 0)], [("Ashy", 0, 0), ("Suri", 0, 0)],
               MatchResult.HOME_WIN, 9, 0),
    ]
    w = calculate_season_wrapped("skanrocky", matches, "2026-11")
    assert (w["player"], w["matches_played"], w["goals"], w["wins"], w["losses"]) == ("Skan", 3, 6, 2, 1)
    assert w["best_match"]["goals"] == 4 and w["hattricks"] == 1
    assert w["partner"]["player"] == "Suri" and w["partner"]["wins"] == 2
    assert w["nemesis"]["player"] in ("Ashy", "Suri") and w["nemesis"]["losses"] == 1
    assert w["rank"] == 1
    assert calculate_season_wrapped("Jonny", matches, "2026-11") is None

    from visuals import render_wrapped_gif

    gif = Image.open(render_wrapped_gif(w))
    assert gif.format == "GIF" and gif.n_frames >= 6


def test_stats_context_has_partnerships_and_head_to_head() -> None:
    matches = [_match("M1", "2026-12-01 20:00:00", [("Skan", 2, 0), ("Suri", 1, 1)], [("Ashy", 0, 0), ("Annie", 0, 0)],
                      MatchResult.HOME_WIN, 3, 0)]
    context = build_stats_context(matches, now=datetime(2026, 12, 12))
    assert "Skan + Suri: 1 together, 1 wins" in context
    assert "Ashy vs Skan: 1 matches, Ashy won 0, Skan won 1" in context


async def test_answer_question_strips_reasoning_and_names_asker(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def _create(**kwargs):
        seen.update(kwargs)
        response = MagicMock()
        response.choices[0].message.content = "<think>hmm</think>You win most with Suri."
        return response

    client = MagicMock()
    client.chat.completions.create.side_effect = _create
    monkeypatch.setattr(engagement, "Groq", MagicMock(return_value=client))

    answer = await engagement.answer_question("who do I win most with?", "DATA", ["k"], "m", asker="Skan")
    assert answer == "You win most with Suri."
    assert "plays as Skan" in seen["messages"][0]["content"]


# --- Card art --------------------------------------------------------------


def test_card_renders_form_dots_and_reveal_gif() -> None:
    from visuals import render_card_reveal_gif, render_fc27_card

    card = {"player": "Tester", "position": "ST", "rating": 91, "pace": 90, "shooting": 92, "passing": 85,
            "dribbling": 88, "defending": 70, "physical": 80, "matches_played": 20, "goals": 25, "assists": 10,
            "win_rate": 60.0, "clean_sheets": 3, "goals_conceded": 30, "recent_form": ["W", "L", "D", "W", "W"]}
    png = Image.open(render_fc27_card(card))
    assert png.size == (460, 660)
    def _count(colour, centre_x):
        return sum(
            png.getpixel((x, y))[:3] == colour for x in range(centre_x - 8, centre_x + 9) for y in range(372, 389)
        )

    # Dots run oldest to newest, left to right: W L D W W
    first_x = 230 - 2 * 26 + 18
    assert _count((46, 204, 113), first_x + 4 * 26) > 40
    assert _count((231, 76, 60), first_x + 1 * 26) > 40

    gif = Image.open(render_card_reveal_gif(dict(card, card_type="CHAMPION", tier_label="CHAMPION · NOV 2026")))
    assert gif.format == "GIF" and gif.n_frames > 10
    gif_bytes = render_card_reveal_gif(card).getbuffer().nbytes
    assert gif_bytes < 8 * 1024 * 1024


def test_card_stats_include_recent_form_oldest_first() -> None:
    from stats import calculate_player_card_stats

    matches = [
        _match("M1", "2026-12-01 20:00:00", [("Skan", 1, 0), ("Suri", 0, 0)], [("Ashy", 0, 0), ("Annie", 0, 0)],
               MatchResult.HOME_WIN, 1, 0),
        _match("M2", "2026-12-02 20:00:00", [("Skan", 0, 0), ("Suri", 0, 0)], [("Ashy", 1, 0), ("Annie", 0, 0)],
               MatchResult.AWAY_WIN, 0, 1),
    ]
    records = [{"player": "Skan", "matches_played": 2, "goals": 1, "assists": 0, "wins": 1, "win_rate": 50.0}]
    assert calculate_player_card_stats("Skan", records, matches)["recent_form"] == ["W", "L"]


async def test_motm_view_excuse_button_opens_modal(tmp_path: Path) -> None:
    from commands_handler import MOTMVoteView

    view = MOTMVoteView("M1", ["Skan", "Suri"], discord.Embed(title="x"), data_dir=tmp_path)
    assert len(view.children) == 3
    inter = _inter()
    await view.children[-1].callback(inter)
    modal = inter.response.send_modal.call_args.args[0]
    assert isinstance(modal, engagement_commands.ExcuseModal) and modal.match_id == "M1"

    await view.on_timeout()
    assert all(item.disabled for item in view.children)
