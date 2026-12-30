"""Discord commands and automatic posts for group tables, awards, year review and the player list."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

import discord
from discord import app_commands

import commands_handler as ch
from config import BotConfig
from engagement import (
    EngagementState,
    ExcuseStore,
    SeasonStore,
    parse_season_key,
    previous_season_key,
    season_key,
    seasons_with_matches,
)
from engagement_commands import (
    NO_MENTIONS,
    _announcement_channel,
    _gif_file,
    data_dir_for,
    make_player_autocomplete,
    make_season_autocomplete,
)
from excel_manager import ExcelManager
from insights import (
    CLUTCH_MIN_GAMES,
    calculate_awards,
    calculate_clutch,
    calculate_matchup_grid,
    calculate_race,
    calculate_year_review,
)
from roster import add_alias, add_player, check_alias, load_roster, remove_alias
from visuals import render_matchup_grid, render_race_gif, render_slideshow_gif

if TYPE_CHECKING:
    from bot import EFootballBot

LOGGER = logging.getLogger("efootball_bot.insight_commands")

# Earlier months and years finished before these posts existed, so they are never posted on their own
AWARDS_FIRST_SEASON = "2026-12"
REVIEW_FIRST_YEAR = 2026


def _plain(text: str) -> str:
    """Text the image font can draw (it has no emoji)."""
    return " ".join("".join(c for c in text if ord(c) < 0x2500).split())


def _joined(names: List[str]) -> str:
    return " & ".join(names)


# ---------------------------------------------------------------------------
# Embeds and slides
# ---------------------------------------------------------------------------


def build_clutch_embed(clutch: dict) -> discord.Embed:
    embed = discord.Embed(title="🧊 Clutch Table: one-goal matches", color=discord.Color.teal())
    lines = []
    for i, r in enumerate(clutch["ranked"], start=1):
        lines.append(
            f"`#{i}` **{r['player']}** — {r['win_rate']:.0f}% ({r['wins']}W {r['losses']}L) · "
            f"{r['goals']}G {r['assists']}A"
        )
    embed.description = "\n".join(lines) or f"Nobody has played {CLUTCH_MIN_GAMES} one-goal matches yet."
    if clutch["unranked"]:
        embed.add_field(
            name=f"Under {CLUTCH_MIN_GAMES} one-goal matches",
            value=" · ".join(f"{r['player']} {r['wins']}W {r['losses']}L" for r in clutch["unranked"])[:1024],
            inline=False,
        )
    embed.set_footer(text=f"{clutch['matches']} of {clutch['total_matches']} matches were decided by one goal")
    return embed


AWARD_ICONS = {
    "Season Champion": "👑",
    "Golden Boot": "👟",
    "Best Playmaker": "🎯",
    "Best Duo": "🤝",
    "Best Defence": "🧱",
    "Worst Excuse": "🤡",
}


def build_awards_embed(data: dict, so_far: bool = False) -> discord.Embed:
    embed = discord.Embed(
        title=f"🏅 Awards Night: {data['season_label']}{' (so far)' if so_far else ''}",
        color=discord.Color.gold(),
    )
    for award in data["awards"]:
        joiner = " & " if award["title"] == "Best Duo" else ", "
        embed.add_field(
            name=f"{AWARD_ICONS.get(award['title'], '🏆')} {award['title']}",
            value=f"**{joiner.join(award['winners'])}**\n{award['detail']}"[:1024],
            inline=True,
        )
    embed.set_footer(text=f"From {data['matches']} matches")
    return embed


def awards_slides(data: dict, so_far: bool = False) -> tuple:
    slides = [("AWARDS NIGHT", data["season_label"], [f"{data['matches']} matches{' so far' if so_far else ''}"])]
    photos: List[Optional[str]] = [None]
    for award in data["awards"]:
        winners = award["winners"]
        slides.append((award["title"].upper(), _plain(_joined(winners)) or "?", [_plain(award["detail"])]))
        photos.append(winners[0] if len(winners) == 1 else None)
    return slides, photos


def _leader_text(entry: Optional[dict], unit: str) -> str:
    return f"**{_joined(entry['players'])}** ({entry['value']} {unit})" if entry else "—"


def build_year_embed(review: dict) -> discord.Embed:
    so_far = " so far" if review["so_far"] else ""
    embed = discord.Embed(
        title=f"🎆 {review['year']} Year in Review{so_far}",
        description=(
            f"Since {review['first_date']:%d %B}: **{review['matches']}** matches on **{review['nights']}** nights, "
            f"**{review['players']}** players, **{review['goals']}** goals and **{review['assists']}** assists. "
            f"**{review['one_goal_matches']}** matches came down to one goal."
        ),
        color=discord.Color.magenta(),
    )
    duo, best, night = review["best_duo"], review["best_performance"], review["busiest_night"]
    embed.add_field(name="👟 Top scorer", value=_leader_text(review["top_scorer"], "goals"), inline=True)
    embed.add_field(name="🎯 Top assister", value=_leader_text(review["top_assister"], "assists"), inline=True)
    embed.add_field(name="🏆 Most wins", value=_leader_text(review["most_wins"], "wins"), inline=True)
    embed.add_field(name="🎮 Most matches", value=_leader_text(review["most_matches"], "played"), inline=True)
    if duo:
        embed.add_field(
            name="🤝 Best duo", value=f"**{_joined(duo['players'])}** ({duo['wins']} wins in {duo['played']})", inline=True
        )
    embed.add_field(
        name="🌟 Best performance",
        value=f"**{best['player']}** {best['goals']}G {best['assists']}A on {best['date']:%d %b}",
        inline=True,
    )
    embed.add_field(
        name="💥 Biggest win",
        value=f"{review['biggest_win']['scoreline']} ({review['biggest_win']['date']:%d %b})",
        inline=False,
    )
    embed.add_field(name="🌙 Longest night", value=f"{night['matches']} matches on {night['date']:%d %b}", inline=True)
    embed.add_field(name="🎩 Hat-tricks", value=str(review["hattricks"]), inline=True)
    embed.add_field(name="🗯️ Excuses filed", value=str(review["excuses"]), inline=True)
    if review["champions"]:
        embed.add_field(
            name="👑 Monthly champions",
            value="\n".join(f"{c['label']}: **{c['player']}**" for c in review["champions"])[:1024],
            inline=False,
        )
    return embed


def year_slides(review: dict) -> tuple:
    slides = [(
        "YEAR IN REVIEW",
        str(review["year"]),
        [f"{review['matches']} matches on {review['nights']} nights", f"{review['goals']} goals, {review['assists']} assists"],
    )]
    photos: List[Optional[str]] = [None]
    for kicker, key, unit in (
        ("TOP SCORER", "top_scorer", "goals"),
        ("TOP ASSISTER", "top_assister", "assists"),
        ("MOST WINS", "most_wins", "wins"),
        ("NEVER MISSED A GAME (ALMOST)", "most_matches", "matches"),
    ):
        entry = review[key]
        if entry:
            slides.append((kicker, _joined(entry["players"]), [f"{entry['value']} {unit}"]))
            photos.append(entry["players"][0] if len(entry["players"]) == 1 else None)
    duo = review["best_duo"]
    if duo:
        slides.append(("BEST DUO", _joined(duo["players"]), [f"{duo['wins']} wins in {duo['played']} matches together"]))
        photos.append(None)
    best = review["best_performance"]
    slides.append(("BEST PERFORMANCE", best["player"], [f"{best['goals']} goals, {best['assists']} assists on {best['date']:%d %B}"]))
    photos.append(best["player"])
    slides.append(("SEE YOU NEXT SEASON", f"{review['matches']} matches", ["and counting"]))
    photos.append(None)
    return slides, photos


async def _awards_message(excel_manager: ExcelManager, key: str, so_far: bool):
    """(embed, GIF or None) for a month's awards, or None if nothing was played."""
    matches = await excel_manager.get_all_matches()
    excuses = ExcuseStore(data_dir_for(excel_manager)).all()
    data = calculate_awards(matches, excuses, key)
    if not data:
        return None
    slides, photos = awards_slides(data, so_far)
    file = await _gif_file(lambda _: render_slideshow_gif(slides, photos), data, f"awards_{key}.gif")
    embed = build_awards_embed(data, so_far)
    if file:
        embed.set_image(url=f"attachment://{file.filename}")
    return embed, file


async def _year_message(excel_manager: ExcelManager, year: int, now: Optional[datetime] = None):
    matches = await excel_manager.get_all_matches()
    data_dir = data_dir_for(excel_manager)
    review = calculate_year_review(
        matches, ExcuseStore(data_dir).all(), year, champions=SeasonStore(data_dir).all_champions(), now=now
    )
    if not review:
        return None
    slides, photos = year_slides(review)
    file = await _gif_file(lambda _: render_slideshow_gif(slides, photos), review, f"review_{year}.gif")
    embed = build_year_embed(review)
    if file:
        embed.set_image(url=f"attachment://{file.filename}")
    return embed, file


async def _send(target, embed: discord.Embed, file: Optional[discord.File], **kwargs) -> None:
    if file:
        kwargs["file"] = file
    await target.send(embed=embed, allowed_mentions=NO_MENTIONS, **kwargs)


class ConfirmAliasView(discord.ui.View):
    """Asks before a nickname moves saved matches to another player, which can't be undone."""

    def __init__(self, excel_manager: ExcelManager, nickname: str, player: str) -> None:
        super().__init__(timeout=120)
        self.excel_manager = excel_manager
        self.nickname = nickname
        self.player = player

    @discord.ui.button(label="Merge them", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.defer()
        message = await apply_alias(self.excel_manager, self.nickname, self.player)
        await interaction.edit_original_response(content=message, view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Nothing was changed.", view=None)


async def apply_alias(excel_manager: ExcelManager, nickname: str, player: str) -> str:
    """Saves the nickname and, if it has past matches, moves them. Returns the reply text."""
    data_dir = data_dir_for(excel_manager)
    try:
        # Checked again: matches may have been saved while the confirmation was open
        checked = check_alias(nickname, player, await excel_manager.get_all_matches())
    except ValueError as exc:
        return f"❌ {exc}"
    backup = None
    if checked["matches"]:
        backup = excel_manager.create_backup(data_dir / "backups" / "before_alias")
        if backup is None:
            return "❌ Couldn't back up the match workbook, so nothing was changed."
    add_alias(data_dir, checked)
    done = f"✅ **{checked['nickname']}** now counts as **{checked['player']}**."
    if not checked["matches"]:
        return done
    try:
        await excel_manager.update_leaderboard_sheet([])
    except Exception as exc:
        LOGGER.error("Could not merge %s into %s: %s", nickname, player, exc)
        remove_alias(data_dir, nickname)
        return "❌ Couldn't update the match workbook (is it open in Excel?). Nothing was changed."
    return f"{done} Moved {checked['matches']} saved match(es). Backup: `{backup.name}`."


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def register_insight_commands(
    tree: app_commands.CommandTree,
    config: BotConfig,
    excel_manager: ExcelManager,
) -> None:
    """Registers the grid, clutch, race, awards, year review and player list commands."""
    data_dir = data_dir_for(excel_manager)
    load_roster(data_dir)
    player_ac = make_player_autocomplete(excel_manager)
    season_ac = make_season_autocomplete(excel_manager)

    async def _blocked(interaction: discord.Interaction, admin_only: bool = False) -> bool:
        err = ch.check_guild_and_channel(interaction, config)
        if not err and admin_only and not ch.is_user_admin(interaction, config):
            err = "Only server administrators can change the player list."
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return True
        return False

    async def _bad_season(interaction: discord.Interaction, season: Optional[str]) -> bool:
        if season and parse_season_key(season) is None:
            await interaction.response.send_message("❌ Pick a season from the list (format YYYY-MM).", ephemeral=True)
            return True
        return False

    @tree.command(name="who-beats-who", description="Grid of every player's record against every other player.")
    async def who_beats_who(interaction: discord.Interaction) -> None:
        if await _blocked(interaction):
            return
        await interaction.response.defer()
        grid = calculate_matchup_grid(await excel_manager.get_all_matches())
        if not grid["players"]:
            await interaction.followup.send("📋 No matches recorded yet.")
            return
        buf = await asyncio.to_thread(render_matchup_grid, grid)
        await interaction.followup.send(file=discord.File(fp=buf, filename="who_beats_who.png"))

    @tree.command(name="clutch", description="Who wins the matches decided by a single goal.")
    async def clutch(interaction: discord.Interaction) -> None:
        if await _blocked(interaction):
            return
        await interaction.response.defer()
        await interaction.followup.send(embed=build_clutch_embed(calculate_clutch(await excel_manager.get_all_matches())))

    @tree.command(name="race", description="Animated race for goals and assists through a month.")
    @app_commands.describe(season="Month (defaults to the latest one played)", stat="What to race on")
    @app_commands.autocomplete(season=season_ac)
    @app_commands.choices(stat=[
        app_commands.Choice(name="Goals + assists", value="both"),
        app_commands.Choice(name="Goals", value="goals"),
        app_commands.Choice(name="Assists", value="assists"),
    ])
    async def race(
        interaction: discord.Interaction,
        season: Optional[str] = None,
        stat: Optional[app_commands.Choice[str]] = None,
    ) -> None:
        if await _blocked(interaction) or await _bad_season(interaction, season):
            return
        await interaction.response.defer()
        matches = await excel_manager.get_all_matches()
        keys = seasons_with_matches(matches)
        data = calculate_race(matches, season or keys[0]) if (season or keys) else None
        if not data:
            await interaction.followup.send("📋 No matches recorded for that month.")
            return
        mode = stat.value if stat else "both"
        file = await _gif_file(lambda d: render_race_gif(d, mode), data, f"race_{data['season']}.gif")
        if file:
            await interaction.followup.send(content=f"🏁 **{data['season_label']} race**", file=file)
        else:
            await interaction.followup.send("⚠️ I couldn't draw the race. Check the bot log.")

    @tree.command(name="awards", description="Monthly awards: Golden Boot, Playmaker, Duo, Defence and more.")
    @app_commands.describe(season="Month (defaults to the last finished one)")
    @app_commands.autocomplete(season=season_ac)
    async def awards(interaction: discord.Interaction, season: Optional[str] = None) -> None:
        if await _blocked(interaction) or await _bad_season(interaction, season):
            return
        await interaction.response.defer()
        now = datetime.now()
        keys = seasons_with_matches(await excel_manager.get_all_matches())
        finished = [k for k in keys if k < season_key(now)]
        key = season or (finished or keys or [season_key(now)])[0]
        parsed = parse_season_key(key)
        message = await _awards_message(excel_manager, key, so_far=season_key(parsed) >= season_key(now))
        if not message:
            await interaction.followup.send("📋 No matches recorded for that month.")
            return
        await _send(interaction.followup, *message)

    @tree.command(name="year-review", description="The whole group's year in one recap.")
    @app_commands.describe(year="Year (defaults to this one, or last year during January)")
    async def year_review(
        interaction: discord.Interaction, year: Optional[app_commands.Range[int, 2020, 2100]] = None
    ) -> None:
        if await _blocked(interaction):
            return
        await interaction.response.defer()
        now = datetime.now()
        chosen = year or (now.year - 1 if now.month == 1 else now.year)
        message = await _year_message(excel_manager, chosen)
        if not message:
            await interaction.followup.send(f"📋 No matches recorded in {chosen}.")
            return
        await _send(interaction.followup, *message)

    @tree.command(name="add-player", description="Register a new player (admin only).")
    @app_commands.describe(name="The name they'll appear under")
    async def add_player_command(interaction: discord.Interaction, name: str) -> None:
        if await _blocked(interaction, admin_only=True):
            return
        try:
            saved = add_player(data_dir, name)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        await interaction.response.send_message(
            f"✅ **{saved}** added. Link their gamertags with `/alias`.", allowed_mentions=NO_MENTIONS
        )

    @tree.command(name="alias", description="Link a gamertag or nickname to a player (admin only).")
    @app_commands.describe(
        nickname="The gamertag or nickname as it shows up in matches",
        player="Who it is. Leave empty to remove a nickname you added.",
    )
    @app_commands.autocomplete(player=player_ac)
    async def alias_command(interaction: discord.Interaction, nickname: str, player: Optional[str] = None) -> None:
        if await _blocked(interaction, admin_only=True):
            return
        await interaction.response.defer(ephemeral=True)
        try:
            if not player:
                target = remove_alias(data_dir, nickname)
                await interaction.followup.send(
                    f"🗑️ Removed **{nickname}** (was **{target}**). "
                    "Matches already moved to that player stay with them.",
                    ephemeral=True,
                )
                return
            checked = check_alias(nickname, player, await excel_manager.get_all_matches())
        except ValueError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        if checked["matches"]:
            await interaction.followup.send(
                f"⚠️ **{checked['nickname']}** already has {checked['matches']} saved match(es). "
                f"Merging moves them to **{checked['player']}** for good; removing the nickname won't move them back.",
                view=ConfirmAliasView(excel_manager, checked["nickname"], checked["player"]),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            await apply_alias(excel_manager, checked["nickname"], checked["player"]), ephemeral=True
        )


# ---------------------------------------------------------------------------
# Automatic posts (run hourly by the bot)
# ---------------------------------------------------------------------------


async def announce_awards_if_due(bot: "EFootballBot", now: Optional[datetime] = None) -> bool:
    """Posts last month's awards once."""
    now = now or datetime.now()
    key = previous_season_key(now)
    state = EngagementState(data_dir_for(bot.excel_manager))
    if key < AWARDS_FIRST_SEASON or state.done("awards_announced", key):
        return False
    message = await _awards_message(bot.excel_manager, key, so_far=False)
    if not message:
        state.mark("awards_announced", key)
        return False
    channel = await _announcement_channel(bot)
    if channel is None:
        return False
    await _send(channel, *message, content="🏅 **Awards night!**")
    state.mark("awards_announced", key)
    return True


async def announce_year_review_if_due(bot: "EFootballBot", now: Optional[datetime] = None) -> bool:
    """Posts last year's review once, during January."""
    now = now or datetime.now()
    year = now.year - 1
    state = EngagementState(data_dir_for(bot.excel_manager))
    if now.month != 1 or year < REVIEW_FIRST_YEAR or state.done("years_reviewed", str(year)):
        return False
    message = await _year_message(bot.excel_manager, year, now=now)
    if not message:
        state.mark("years_reviewed", str(year))
        return False
    channel = await _announcement_channel(bot)
    if channel is None:
        return False
    await _send(channel, *message, content=f"🎆 **Happy New Year! Here's your {year}.**")
    state.mark("years_reviewed", str(year))
    return True


async def run_insight_automation(bot: "EFootballBot", now: Optional[datetime] = None) -> None:
    for job in (announce_awards_if_due, announce_year_review_if_due):
        try:
            await job(bot, now)
        except Exception as exc:
            LOGGER.warning("Automatic post %s failed: %s", job.__name__, exc)
