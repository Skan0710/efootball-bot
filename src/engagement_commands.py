"""Discord commands, views and automatic posts for the engagement features."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Optional

import discord
from discord import app_commands

import commands_handler as ch
from config import BotConfig
from engagement import (
    EXCUSE_PRESETS,
    MAX_GOAL_ENTRIES_PER_USER,
    ON_THIS_DAY_POST_HOUR,
    EngagementState,
    ExcuseStore,
    GoalStore,
    KickoffStore,
    SeasonStore,
    answer_question,
    build_champion_card,
    build_stats_context,
    calculate_season_wrapped,
    champion_for_season,
    describe_score,
    find_on_this_day,
    kickoff_is_open,
    kickoff_is_stale,
    kickoff_label,
    kickoff_locks_at,
    known_players,
    parse_season_key,
    previous_season_key,
    rank_excuses,
    season_bounds,
    season_key,
    season_label,
    season_standings,
    seasons_with_matches,
    week_key,
)
from excel_manager import ExcelManager
from models import PLAYER_CANONICAL_MAP, canonicalize_player_name
from stats import calculate_player_card_stats, get_calendar_week_bounds
from visuals import render_card_reveal_gif, render_fc27_card, render_wrapped_gif

if TYPE_CHECKING:
    from bot import EFootballBot

LOGGER = logging.getLogger("efootball_bot.engagement_commands")

# User-written and AI-written text is posted publicly; never let it ping anyone
NO_MENTIONS = discord.AllowedMentions.none()
MEDALS = ["🥇", "🥈", "🥉"]


def data_dir_for(excel_manager: ExcelManager) -> Path:
    return excel_manager.workbook_path.parent


def _ts(dt: datetime) -> int:
    return int(dt.timestamp())


# ---------------------------------------------------------------------------
# Autocomplete
# ---------------------------------------------------------------------------


def make_player_autocomplete(excel_manager: ExcelManager):
    async def _autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[str]]:
        names: Dict[str, str] = {n.lower(): n for n in set(PLAYER_CANONICAL_MAP.values())}
        try:
            for r in await excel_manager.get_leaderboard_from_sheet():
                p = str(r.get("player", "")).strip()
                if p:
                    names[p.lower()] = p
        except Exception:
            pass
        query = current.strip().lower()
        return [
            app_commands.Choice(name=n, value=n)
            for n in sorted(names.values(), key=str.lower)
            if not query or query in n.lower()
        ][:25]

    return _autocomplete


def make_season_autocomplete(excel_manager: ExcelManager):
    async def _autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[str]]:
        try:
            keys = seasons_with_matches(await excel_manager.get_all_matches())
        except Exception:
            return []
        query = current.strip().lower()
        return [
            app_commands.Choice(name=season_label(k), value=k)
            for k in keys
            if not query or query in season_label(k).lower() or query in k
        ][:25]

    return _autocomplete


# ---------------------------------------------------------------------------
# Kickoff
# ---------------------------------------------------------------------------


def _average_ovr(players: List[str], records: List[dict], matches: list) -> Optional[float]:
    ratings = []
    for p in players:
        try:
            card = calculate_player_card_stats(p, records, matches)
        except Exception:
            card = None
        if card:
            ratings.append(card["rating"])
    return round(sum(ratings) / len(ratings), 1) if ratings else None


def build_kickoff_embed(kickoff: dict, ovr_home: Optional[float], ovr_away: Optional[float], closed: bool = False) -> discord.Embed:
    picks = ch.PREDICTIONS_MANAGER.get_all_pending()
    locks = kickoff_locks_at(kickoff)
    embed = discord.Embed(
        title=f"⚽ Kickoff: {' & '.join(kickoff['home'])} vs {' & '.join(kickoff['away'])}",
        color=discord.Color.dark_grey() if closed else discord.Color.blue(),
    )
    home_ovr = f" · avg OVR {ovr_home:g}" if ovr_home else ""
    away_ovr = f" · avg OVR {ovr_away:g}" if ovr_away else ""
    embed.add_field(name="🏠 Home", value=f"{' & '.join(kickoff['home'])}{home_ovr}", inline=True)
    embed.add_field(name="✈️ Away", value=f"{' & '.join(kickoff['away'])}{away_ovr}", inline=True)
    if closed:
        tally = {"Home Win": 0, "Draw": 0, "Away Win": 0}
        for p in picks:
            tally[p.get("outcome", "Home Win")] = tally.get(p.get("outcome", "Home Win"), 0) + 1
        embed.description = (
            f"🔒 **Predictions closed.** {len(picks)} pick(s): "
            f"Home {tally['Home Win']} · Draw {tally['Draw']} · Away {tally['Away Win']}\n"
            "Points are awarded when this match is saved."
        )
    else:
        embed.description = (
            f"Predictions close <t:{_ts(locks)}:R>. Tap a button to pick the result, "
            "or use `/predict` to add an exact score (+3 bonus pts).\n"
            f"🗳️ **{len(picks)}** pick(s) so far."
        )
    embed.set_footer(text=f"Kickoff set by {kickoff['creator_name']} • +1 pt correct result, +3 exact score")
    return embed


class KickoffView(discord.ui.View):
    """One-tap result picks that stop working when predictions close."""

    def __init__(self, kickoff: dict, data_dir: Path, ovr_home: Optional[float], ovr_away: Optional[float]) -> None:
        seconds_left = (kickoff_locks_at(kickoff) - datetime.now()).total_seconds()
        super().__init__(timeout=max(1.0, seconds_left))
        self.kickoff = kickoff
        self.data_dir = data_dir
        self.ovr_home = ovr_home
        self.ovr_away = ovr_away
        self.channel: Optional[discord.abc.Messageable] = None
        self.message_id: Optional[int] = None

    async def _pick(self, interaction: discord.Interaction, outcome: str) -> None:
        active = KickoffStore(self.data_dir).get()
        if not active or active["id"] != self.kickoff["id"]:
            await interaction.response.send_message("This kickoff is no longer active.", ephemeral=True)
            return
        if not kickoff_is_open(active):
            await interaction.response.send_message("🔒 Predictions for this match have closed.", ephemeral=True)
            return
        manager = ch.PREDICTIONS_MANAGER
        existing = manager.get_prediction(interaction.user.id)
        score = existing.get("score") if existing and existing.get("outcome") == outcome else None
        manager.set_prediction(interaction.user.id, interaction.user.display_name, outcome, score)
        await interaction.response.edit_message(
            embed=build_kickoff_embed(self.kickoff, self.ovr_home, self.ovr_away), view=self
        )
        side = {"Home Win": " & ".join(self.kickoff["home"]), "Away Win": " & ".join(self.kickoff["away"])}.get(outcome)
        await interaction.followup.send(
            f"✅ You picked **{outcome}**{f' ({side})' if side else ''}. Add an exact score with `/predict` before it closes.",
            ephemeral=True,
        )

    @discord.ui.button(label="Home win", emoji="🏠", style=discord.ButtonStyle.primary)
    async def home_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._pick(interaction, "Home Win")

    @discord.ui.button(label="Draw", emoji="🤝", style=discord.ButtonStyle.secondary)
    async def draw_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._pick(interaction, "Draw")

    @discord.ui.button(label="Away win", emoji="✈️", style=discord.ButtonStyle.primary)
    async def away_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._pick(interaction, "Away Win")

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        active = KickoffStore(self.data_dir).get()
        if not active or active["id"] != self.kickoff["id"] or self.channel is None or self.message_id is None:
            return
        try:
            # Edit through the channel: the interaction token expires after 15 minutes
            await self.channel.get_partial_message(self.message_id).edit(
                embed=build_kickoff_embed(self.kickoff, self.ovr_home, self.ovr_away, closed=True), view=self
            )
        except Exception as exc:
            LOGGER.debug("Could not close kickoff message: %s", exc)


# ---------------------------------------------------------------------------
# Excuse wall
# ---------------------------------------------------------------------------


def excuse_filed_embed(entry: dict, scoreline: Optional[str]) -> discord.Embed:
    embed = discord.Embed(
        title=f"🗯️ {entry['user_name']} has an excuse",
        description=f"“{entry['text']}”",
        color=discord.Color.dark_orange(),
    )
    if scoreline:
        embed.add_field(name="For", value=f"{scoreline} (`{entry['match_id']}`)", inline=False)
    embed.set_footer(text="Vote for the worst excuse with /excuse-wall")
    return embed


class ExcuseModal(discord.ui.Modal, title="File your excuse"):
    excuse_input = discord.ui.TextInput(
        label="What went wrong?",
        style=discord.TextStyle.short,
        placeholder="Lag spike right as I shot...",
        required=True,
        max_length=150,
    )

    def __init__(self, match_id: str, data_dir: Path, scoreline: Optional[str] = None) -> None:
        super().__init__()
        self.match_id = match_id
        self.data_dir = data_dir
        self.scoreline = scoreline

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            entry = ExcuseStore(self.data_dir).add(
                self.match_id, interaction.user.id, interaction.user.display_name, self.excuse_input.value
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        await interaction.response.send_message(
            embed=excuse_filed_embed(entry, self.scoreline), allowed_mentions=NO_MENTIONS
        )


def build_excuse_wall_embed(excuses: List[dict], title: str) -> discord.Embed:
    embed = discord.Embed(title=title, color=discord.Color.dark_orange())
    if not excuses:
        embed.description = "No excuses filed yet. Lost a match? Use `/excuse`."
        return embed
    lines = []
    for i, e in enumerate(rank_excuses(excuses)[:20], start=1):
        votes = len(e["votes"])
        crown = " 🤡 **worst so far**" if i == 1 and votes else ""
        lines.append(f"**{i}.** {e['user_name']}: “{e['text']}” · {votes} vote{'s' if votes != 1 else ''}{crown}")
    embed.description = "\n".join(lines)
    embed.set_footer(text="Pick the worst excuse below • one vote per match, not your own")
    return embed


class ExcuseWallView(discord.ui.View):
    def __init__(self, data_dir: Path, excuses: List[dict], title: str) -> None:
        super().__init__(timeout=600)
        self.data_dir = data_dir
        self.ids = [e["id"] for e in rank_excuses(excuses)[:25]]
        self.title = title
        options = [
            discord.SelectOption(label=f"{e['user_name']}: {e['text']}"[:100], value=e["id"])
            for e in rank_excuses(excuses)[:25]
        ]
        self.select = discord.ui.Select(placeholder="Vote for the worst excuse", options=options)
        self.select.callback = self._on_vote
        self.add_item(self.select)

    def _current(self) -> List[dict]:
        return [e for e in ExcuseStore(self.data_dir).all() if e["id"] in self.ids]

    async def _on_vote(self, interaction: discord.Interaction) -> None:
        ok, message = ExcuseStore(self.data_dir).vote(self.select.values[0], interaction.user.id)
        if not ok:
            await interaction.response.send_message(f"❌ {message}", ephemeral=True)
            return
        await interaction.response.edit_message(embed=build_excuse_wall_embed(self._current(), self.title), view=self)
        await interaction.followup.send(f"✅ {message}", ephemeral=True)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True


# ---------------------------------------------------------------------------
# Goal of the week
# ---------------------------------------------------------------------------


def _goal_title(entry: dict) -> str:
    who = entry.get("scorer") or entry["user_name"]
    desc = f": {entry['description']}" if entry.get("description") else ""
    return f"{who}'s goal{desc}"


def build_goal_week_embed(entries: List[dict], key: str, voting_open: bool) -> discord.Embed:
    start = datetime.strptime(key, "%Y-%m-%d")
    _, end = get_calendar_week_bounds(reference_date=start)
    embed = discord.Embed(
        title=f"🎬 Goal of the Week — {start:%d %b} to {end:%d %b}",
        color=discord.Color.purple(),
    )
    if not entries:
        embed.description = "No goals entered yet. Scored a banger? Use `/goal-submit`."
        return embed
    ranked = sorted(entries, key=lambda e: (-len(e["votes"]), e["created_at"]))
    lines = []
    for i, e in enumerate(ranked, start=1):
        votes = len(e["votes"])
        lines.append(f"**{i}.** {_goal_title(e)} · [watch]({e['url']}) · {votes} vote{'s' if votes != 1 else ''}")
    embed.description = "\n".join(lines)
    footer = f"Voting closes <t:{_ts(end)}:R>" if voting_open else "Voting has closed"
    embed.add_field(name="​", value=footer, inline=False)
    embed.set_footer(text="One vote per person per week • not your own entry")
    return embed


class GoalVoteView(discord.ui.View):
    def __init__(self, data_dir: Path, key: str) -> None:
        super().__init__(timeout=600)
        self.data_dir = data_dir
        self.key = key
        entries = GoalStore(data_dir).for_week(key)
        options = [
            discord.SelectOption(label=f"{i}. {_goal_title(e)}"[:100], value=e["id"])
            for i, e in enumerate(sorted(entries, key=lambda e: (-len(e["votes"]), e["created_at"]))[:25], start=1)
        ]
        self.select = discord.ui.Select(placeholder="Vote for the best goal", options=options)
        self.select.callback = self._on_vote
        self.add_item(self.select)

    async def _on_vote(self, interaction: discord.Interaction) -> None:
        if week_key(datetime.now()) != self.key:
            await interaction.response.send_message("🔒 Voting for that week has closed.", ephemeral=True)
            return
        store = GoalStore(self.data_dir)
        ok, message = store.vote(self.select.values[0], interaction.user.id)
        if not ok:
            await interaction.response.send_message(f"❌ {message}", ephemeral=True)
            return
        await interaction.response.edit_message(
            embed=build_goal_week_embed(store.for_week(self.key), self.key, voting_open=True), view=self
        )
        await interaction.followup.send(f"✅ {message}", ephemeral=True)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True


# ---------------------------------------------------------------------------
# Seasons and Wrapped helpers
# ---------------------------------------------------------------------------


def standings_lines(standings: List[dict], limit: int = 10) -> List[str]:
    lines = []
    for i, r in enumerate(standings[:limit], start=1):
        badge = MEDALS[i - 1] if i <= 3 else f"`#{i}`"
        lines.append(
            f"{badge} **{r['player']}** — {r['score']:.2f} pts "
            f"({r['goals']}G · {r['assists']}A · {r['wins']}W · {r['matches_played']} MP)"
        )
    return lines


def wrapped_summary(w: dict) -> str:
    parts = [
        f"**{w['matches_played']}** matches · {w['wins']}W {w['draws']}D {w['losses']}L ({w['win_rate']:.0f}%)",
        f"**{w['goals']}** goals · **{w['assists']}** assists",
        f"Best match: {w['best_match']['goals']}G {w['best_match']['assists']}A in {w['best_match']['scoreline']}",
    ]
    if w["partner"]:
        parts.append(f"Partner in crime: **{w['partner']['player']}** ({w['partner']['wins']} wins together)")
    if w["nemesis"]:
        parts.append(f"Nemesis: **{w['nemesis']['player']}** (beat you {w['nemesis']['losses']}×)")
    if w["rank"]:
        parts.append(f"Season finish: **#{w['rank']}** of {w['ranked_players']} · {w['motm_awards']} MOTM")
    return "\n".join(parts)


async def _gif_file(render, data: dict, filename: str) -> Optional[discord.File]:
    try:
        buf = await asyncio.to_thread(render, data)
        return discord.File(fp=buf, filename=filename)
    except Exception as exc:
        LOGGER.warning("Could not render %s: %s", filename, exc)
        return None


def _resolve_asker(interaction: discord.Interaction, as_player: Optional[str], players: List[str]) -> Optional[str]:
    by_lower = {p.lower(): p for p in players}
    candidates = [as_player] if as_player else [
        getattr(interaction.user, "display_name", None),
        getattr(interaction.user, "global_name", None),
        getattr(interaction.user, "name", None),
    ]
    for c in candidates:
        if c:
            found = by_lower.get(canonicalize_player_name(str(c)).lower())
            if found:
                return found
    return None


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def register_engagement_commands(
    tree: app_commands.CommandTree,
    config: BotConfig,
    excel_manager: ExcelManager,
) -> None:
    """Registers kickoff, season, Wrapped, excuse, goal of the week, on this day and ask commands."""
    data_dir = data_dir_for(excel_manager)
    player_ac = make_player_autocomplete(excel_manager)
    season_ac = make_season_autocomplete(excel_manager)

    async def _blocked(interaction: discord.Interaction) -> bool:
        err = ch.check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return True
        return False

    # /kickoff
    @tree.command(name="kickoff", description="Set the teams for the next match and open predictions until kickoff.")
    @app_commands.describe(
        home="Home team players, e.g. 'Skan, Suri'",
        away="Away team players, e.g. 'Ashy, Annie'",
        lock_minutes="Minutes until predictions close (1-120, default 10)",
    )
    async def kickoff(
        interaction: discord.Interaction,
        home: str,
        away: str,
        lock_minutes: app_commands.Range[int, 1, 120] = 10,
    ) -> None:
        if await _blocked(interaction):
            return
        home_p = ch.parse_players_from_team_param(home)
        away_p = ch.parse_players_from_team_param(away)
        overlap = {p.lower() for p in home_p} & {p.lower() for p in away_p}
        problem = None
        if len(home_p) < 2 or len(away_p) < 2:
            problem = "Each team needs at least 2 players, separated by commas."
        elif len(home_p) != len(away_p):
            problem = f"Teams must be the same size (got {len(home_p)} vs {len(away_p)})."
        elif len({p.lower() for p in home_p}) != len(home_p) or len({p.lower() for p in away_p}) != len(away_p):
            problem = "A player is listed twice in the same team."
        elif overlap:
            problem = f"{', '.join(sorted(overlap))} can't be on both teams."
        if problem:
            await interaction.response.send_message(f"❌ {problem}", ephemeral=True)
            return

        store = KickoffStore(data_dir)
        active = store.get()
        if active and not kickoff_is_stale(active):
            if interaction.user.id != active["creator_id"] and not ch.is_user_admin(interaction, config):
                await interaction.response.send_message(
                    f"⚠️ A kickoff is already running: **{kickoff_label(active)}**. "
                    "Its creator or an admin can end it with `/kickoff-cancel`.",
                    ephemeral=True,
                )
                return

        await interaction.response.defer()
        voided = ch.PREDICTIONS_MANAGER.clear_pending()
        records = await excel_manager.get_leaderboard_from_sheet()
        matches = await excel_manager.get_all_matches()
        ovr_home = _average_ovr(home_p, records, matches)
        ovr_away = _average_ovr(away_p, records, matches)

        new_kickoff = store.start(home_p, away_p, int(lock_minutes), interaction.user.id, interaction.user.display_name)
        view = KickoffView(new_kickoff, data_dir, ovr_home, ovr_away)
        note = f"\n♻️ {voided} pick(s) from the previous kickoff were voided." if voided else ""
        message = await interaction.followup.send(
            content=f"📣 **Kickoff!** Get your predictions in before <t:{_ts(kickoff_locks_at(new_kickoff))}:t>.{note}",
            embed=build_kickoff_embed(new_kickoff, ovr_home, ovr_away),
            view=view,
            wait=True,
        )
        view.channel = interaction.channel
        view.message_id = getattr(message, "id", None)

    # /kickoff-cancel
    @tree.command(name="kickoff-cancel", description="Cancel the open kickoff and void its predictions (creator or admin).")
    async def kickoff_cancel(interaction: discord.Interaction) -> None:
        if await _blocked(interaction):
            return
        store = KickoffStore(data_dir)
        active = store.get()
        if not active:
            await interaction.response.send_message("There's no kickoff to cancel.", ephemeral=True)
            return
        if interaction.user.id != active["creator_id"] and not ch.is_user_admin(interaction, config):
            await interaction.response.send_message(
                "❌ Only the person who started this kickoff or an admin can cancel it.", ephemeral=True
            )
            return
        store.clear()
        voided = ch.PREDICTIONS_MANAGER.clear_pending()
        await interaction.response.send_message(
            f"🛑 Kickoff **{kickoff_label(active)}** cancelled. {voided} pick(s) voided.",
            allowed_mentions=NO_MENTIONS,
        )

    # /season
    @tree.command(name="season", description="Monthly season standings, time left, and champion cards.")
    @app_commands.describe(season="Season month (defaults to the current one)")
    @app_commands.autocomplete(season=season_ac)
    async def season(interaction: discord.Interaction, season: Optional[str] = None) -> None:
        if await _blocked(interaction):
            return
        now = datetime.now()
        key = season or season_key(now)
        if parse_season_key(key) is None:
            await interaction.response.send_message("❌ Pick a season from the list (format YYYY-MM).", ephemeral=True)
            return
        await interaction.response.defer()
        matches = await excel_manager.get_all_matches()
        standings = season_standings(matches, key)
        label = season_label(key)
        if not standings:
            await interaction.followup.send(f"📋 No matches recorded in the **{label}** season.")
            return

        is_current = key == season_key(now)
        embed = discord.Embed(
            title=f"🏆 Season {label}",
            color=discord.Color.gold() if not is_current else discord.Color.blue(),
        )
        file: Optional[discord.File] = None
        if is_current:
            _, end = season_bounds(key)
            embed.description = (
                f"Season ends <t:{_ts(end)}:R>. **{standings[0]['player']}** leads the race to be champion.\n\n"
                + "\n".join(standings_lines(standings))
            )
        else:
            records = await excel_manager.get_leaderboard_from_sheet()
            champ = champion_for_season(key, matches, records, SeasonStore(data_dir))
            embed.description = (
                f"👑 Champion: **{champ['player']}** ({champ['score']:.2f} pts)\n\n" + "\n".join(standings_lines(standings))
            )
            if champ and champ.get("card"):
                try:
                    buf = await asyncio.to_thread(render_fc27_card, champ["card"])
                    file = discord.File(fp=buf, filename=f"champion_{key}.png")
                    embed.set_image(url=f"attachment://champion_{key}.png")
                except Exception as exc:
                    LOGGER.warning("Could not render champion card: %s", exc)
        embed.set_footer(text="Season score = Player of the Month score for that calendar month")
        if file:
            await interaction.followup.send(embed=embed, file=file)
        else:
            await interaction.followup.send(embed=embed)

    # /champions
    @tree.command(name="champions", description="Every monthly season champion so far.")
    async def champions(interaction: discord.Interaction) -> None:
        if await _blocked(interaction):
            return
        await interaction.response.defer()
        matches = await excel_manager.get_all_matches()
        records = await excel_manager.get_leaderboard_from_sheet()
        store = SeasonStore(data_dir)
        current = season_key(datetime.now())
        finished = [k for k in seasons_with_matches(matches) if k < current]
        if not finished:
            await interaction.followup.send("🏆 No season has finished yet. The first champion is crowned at the end of the month!")
            return
        lines, titles = [], {}
        for k in finished:
            champ = store.get_champion(k)
            if champ is None:
                standings = season_standings(matches, k)
                champ = {"player": standings[0]["player"], "score": standings[0]["score"]} if standings else None
            if champ:
                titles[champ["player"]] = titles.get(champ["player"], 0) + 1
                lines.append(f"👑 **{season_label(k)}** — {champ['player']} ({champ['score']:.2f} pts)")
        embed = discord.Embed(title="🏆 Season Champions", description="\n".join(lines), color=discord.Color.gold())
        embed.add_field(
            name="Titles",
            value=" · ".join(f"**{p}** ×{n}" for p, n in sorted(titles.items(), key=lambda kv: -kv[1])),
            inline=False,
        )
        embed.set_footer(text="See a champion's card with /season")
        await interaction.followup.send(embed=embed)

    # /wrapped
    @tree.command(name="wrapped", description="Animated recap of a player's season.")
    @app_commands.describe(player="Select player", season="Season month (defaults to the last one they played)")
    @app_commands.autocomplete(player=player_ac, season=season_ac)
    async def wrapped(interaction: discord.Interaction, player: str, season: Optional[str] = None) -> None:
        if await _blocked(interaction):
            return
        if season and parse_season_key(season) is None:
            await interaction.response.send_message("❌ Pick a season from the list (format YYYY-MM).", ephemeral=True)
            return
        await interaction.response.defer()
        matches = await excel_manager.get_all_matches()
        now = datetime.now()
        keys = [season] if season else [previous_season_key(now), season_key(now)]
        data = None
        for k in keys:
            data = calculate_season_wrapped(player, matches, k)
            if data:
                break
        if not data:
            where = season_label(season) if season else "the last or current season"
            await interaction.followup.send(f"📋 **{canonicalize_player_name(player)}** didn't play in {where}.")
            return
        embed = discord.Embed(
            title=f"🎁 {data['player']}'s {data['season_label']} Wrapped",
            description=wrapped_summary(data),
            color=discord.Color.magenta(),
        )
        file = await _gif_file(render_wrapped_gif, data, f"wrapped_{data['season']}.gif")
        if file:
            embed.set_image(url=f"attachment://{file.filename}")
            await interaction.followup.send(embed=embed, file=file)
        else:
            await interaction.followup.send(embed=embed)

    # /excuse
    @tree.command(name="excuse", description="File your excuse for the latest match.")
    @app_commands.describe(excuse="Your excuse in your own words", preset="Or pick a classic")
    @app_commands.choices(preset=[app_commands.Choice(name=p, value=p) for p in EXCUSE_PRESETS])
    async def excuse(
        interaction: discord.Interaction,
        excuse: Optional[str] = None,
        preset: Optional[app_commands.Choice[str]] = None,
    ) -> None:
        if await _blocked(interaction):
            return
        text = (excuse or "").strip() or (preset.value if preset else "")
        if not text:
            await interaction.response.send_message("❌ Type an excuse or pick a preset.", ephemeral=True)
            return
        matches = await excel_manager.get_all_matches()
        if not matches:
            await interaction.response.send_message("📋 No matches recorded yet. Nothing to excuse!", ephemeral=True)
            return
        latest = matches[-1]
        try:
            entry = ExcuseStore(data_dir).add(latest.match_id, interaction.user.id, interaction.user.display_name, text)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        await interaction.response.send_message(
            embed=excuse_filed_embed(entry, describe_score(latest)), allowed_mentions=NO_MENTIONS
        )

    # /excuse-wall
    @tree.command(name="excuse-wall", description="See the excuses and vote for the worst one.")
    @app_commands.describe(scope="Latest match (default) or this week")
    @app_commands.choices(scope=[
        app_commands.Choice(name="Latest match", value="latest"),
        app_commands.Choice(name="This week", value="week"),
    ])
    async def excuse_wall(interaction: discord.Interaction, scope: Optional[app_commands.Choice[str]] = None) -> None:
        if await _blocked(interaction):
            return
        store = ExcuseStore(data_dir)
        if scope and scope.value == "week":
            start, end = get_calendar_week_bounds()
            excuses = store.between(start, end)
            title = f"🗯️ Excuse Wall — week of {start:%d %b}"
        else:
            matches = await excel_manager.get_all_matches()
            if not matches:
                await interaction.response.send_message("📋 No matches recorded yet.", ephemeral=True)
                return
            latest = matches[-1]
            excuses = store.for_match(latest.match_id)
            title = f"🗯️ Excuse Wall — {describe_score(latest)}"[:256]
        embed = build_excuse_wall_embed(excuses, title)
        if excuses:
            await interaction.response.send_message(
                embed=embed, view=ExcuseWallView(data_dir, excuses, title), allowed_mentions=NO_MENTIONS
            )
        else:
            await interaction.response.send_message(embed=embed)

    # /goal-submit
    @tree.command(name="goal-submit", description="Enter a goal clip for this week's Goal of the Week vote.")
    @app_commands.describe(
        clip="Video or GIF of the goal",
        description="Short description (optional)",
        scorer="Who scored it (optional)",
    )
    @app_commands.autocomplete(scorer=player_ac)
    async def goal_submit(
        interaction: discord.Interaction,
        clip: discord.Attachment,
        description: Optional[str] = None,
        scorer: Optional[str] = None,
    ) -> None:
        if await _blocked(interaction):
            return
        content_type = (clip.content_type or "").lower()
        if not (content_type.startswith("video/") or content_type == "image/gif"):
            await interaction.response.send_message("❌ Upload a video or GIF of the goal.", ephemeral=True)
            return
        limit = interaction.guild.filesize_limit if interaction.guild else 10 * 1024 * 1024
        if clip.size > limit:
            await interaction.response.send_message(
                f"❌ That clip is {clip.size / 1048576:.1f} MB; the limit here is {limit / 1048576:.0f} MB. Trim it and try again.",
                ephemeral=True,
            )
            return
        store = GoalStore(data_dir)
        key = week_key(datetime.now())
        if store.count_for_user(key, interaction.user.id) >= MAX_GOAL_ENTRIES_PER_USER:
            await interaction.response.send_message(
                f"❌ You've already entered {MAX_GOAL_ENTRIES_PER_USER} goals this week.", ephemeral=True
            )
            return

        await interaction.response.defer()
        scorer_name = canonicalize_player_name(scorer) if scorer else ""
        title = _goal_title({"scorer": scorer_name, "user_name": interaction.user.display_name, "description": description or ""})
        file = await clip.to_file()
        message = await interaction.followup.send(
            content=f"🎬 **Goal of the Week entry:** {title}\nVote with `/goal-of-the-week`.",
            file=file,
            allowed_mentions=NO_MENTIONS,
            wait=True,
        )
        try:
            store.add(interaction.user.id, interaction.user.display_name, message.jump_url, description or "", scorer_name)
        except ValueError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)

    # /goal-of-the-week
    @tree.command(name="goal-of-the-week", description="Watch this week's goal entries and vote for the best.")
    @app_commands.describe(week="This week (default) or last week's result")
    @app_commands.choices(week=[
        app_commands.Choice(name="This week", value="this"),
        app_commands.Choice(name="Last week", value="last"),
    ])
    async def goal_of_the_week(interaction: discord.Interaction, week: Optional[app_commands.Choice[str]] = None) -> None:
        if await _blocked(interaction):
            return
        now = datetime.now()
        last = bool(week and week.value == "last")
        key = week_key(get_calendar_week_bounds(reference_date=now, weeks_ago=1)[0] if last else now)
        entries = GoalStore(data_dir).for_week(key)
        embed = build_goal_week_embed(entries, key, voting_open=not last)
        if entries and not last:
            await interaction.response.send_message(embed=embed, view=GoalVoteView(data_dir, key), allowed_mentions=NO_MENTIONS)
        else:
            await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)

    # /onthisday
    @tree.command(name="onthisday", description="The best performance on this date in an earlier month.")
    async def on_this_day(interaction: discord.Interaction) -> None:
        if await _blocked(interaction):
            return
        moment = find_on_this_day(await excel_manager.get_all_matches())
        if not moment:
            await interaction.response.send_message("📅 Nothing happened on this date in earlier months yet.")
            return
        embed = discord.Embed(title="📅 On This Day", description=moment["text"], color=discord.Color.teal())
        embed.set_footer(text=f"Match {moment['match'].match_id}")
        await interaction.response.send_message(embed=embed)

    # /ask
    @tree.command(name="ask", description="Ask a stats question in plain English, e.g. 'who do I win most with?'")
    @app_commands.describe(
        question="Your question",
        as_player="Which player you are, for questions with 'I' or 'me' (optional)",
    )
    @app_commands.autocomplete(as_player=player_ac)
    @app_commands.checks.cooldown(1, 20.0, key=lambda i: i.user.id)
    async def ask(interaction: discord.Interaction, question: app_commands.Range[str, 3, 300], as_player: Optional[str] = None) -> None:
        if await _blocked(interaction):
            return
        keys = config.groq_api_keys
        if not keys:
            await interaction.response.send_message(
                "❌ `/ask` needs a Groq API key (GROQ_API_KEY in `.env`).", ephemeral=True
            )
            return
        await interaction.response.defer()
        matches = await excel_manager.get_all_matches()
        if not matches:
            await interaction.followup.send("📋 No matches recorded yet, so there's nothing to answer from.")
            return
        asker = _resolve_asker(interaction, as_player, known_players(matches))
        context = await asyncio.to_thread(build_stats_context, matches)
        answer = await answer_question(question, context, keys, config.groq_vision_model, asker=asker)
        if not answer:
            await interaction.followup.send("⚠️ I couldn't get an answer right now. Try again in a minute.")
            return
        embed = discord.Embed(title=f"💬 {question}"[:256], description=answer, color=discord.Color.blurple())
        footer = f"Answered by AI from {len(matches)} matches — it can make mistakes"
        if asker:
            footer += f" • asked as {asker}"
        embed.set_footer(text=footer)
        await interaction.followup.send(embed=embed, allowed_mentions=NO_MENTIONS)


# ---------------------------------------------------------------------------
# Automatic posts (run hourly by the bot)
# ---------------------------------------------------------------------------


async def _announcement_channel(bot: "EFootballBot") -> Optional[discord.abc.Messageable]:
    channel_id = bot.bot_config.allowed_channel_id
    if not channel_id:
        return None
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except Exception:
            return None
    return channel if isinstance(channel, discord.abc.Messageable) else None


async def announce_season_if_due(bot: "EFootballBot", now: Optional[datetime] = None) -> bool:
    """Crowns last month's champion once: saves their card, then posts the animated reveal."""
    now = now or datetime.now()
    key = previous_season_key(now)
    data_dir = data_dir_for(bot.excel_manager)
    state = EngagementState(data_dir)
    if state.done("seasons_announced", key):
        return False

    matches = await bot.excel_manager.get_all_matches()
    standings = season_standings(matches, key)
    if not standings:
        state.mark("seasons_announced", key)
        return False

    seasons = SeasonStore(data_dir)
    champ = seasons.get_champion(key)
    if champ is None:
        records = await bot.excel_manager.get_leaderboard_from_sheet()
        card = build_champion_card(standings[0]["player"], records, matches, key)
        champ = seasons.record_champion(key, standings[0], card)

    channel = await _announcement_channel(bot)
    if channel is None:
        return False

    label = season_label(key)
    embed = discord.Embed(
        title=f"👑 {label} Season Champion: {champ['player']}",
        description=(
            f"**{champ['player']}** wins the {label} season with **{champ['score']:.2f}** pts "
            f"({champ['goals']}G · {champ['assists']}A · {champ['wins']}W in {champ['matches_played']} matches).\n\n"
            + "\n".join(standings_lines(standings, limit=3))
            + "\n\n🎁 Everyone can now see their season with `/wrapped`. A new season starts today!"
        ),
        color=discord.Color.gold(),
    )
    file = None
    if champ.get("card"):
        file = await _gif_file(render_card_reveal_gif, champ["card"], f"champion_{key}.gif")
    if file:
        embed.set_image(url=f"attachment://{file.filename}")
        await channel.send(content="🏆 **The season is over!**", embed=embed, file=file)
    else:
        await channel.send(content="🏆 **The season is over!**", embed=embed)
    state.mark("seasons_announced", key)
    return True


async def announce_goal_of_week_if_due(bot: "EFootballBot", now: Optional[datetime] = None) -> bool:
    """Announces last week's Goal of the Week winner once."""
    now = now or datetime.now()
    key = week_key(get_calendar_week_bounds(reference_date=now, weeks_ago=1)[0])
    data_dir = data_dir_for(bot.excel_manager)
    state = EngagementState(data_dir)
    if state.done("goal_weeks_announced", key):
        return False
    winner = GoalStore(data_dir).winner(key)
    if winner is None:
        state.mark("goal_weeks_announced", key)
        return False
    channel = await _announcement_channel(bot)
    if channel is None:
        return False
    votes = len(winner["votes"])
    embed = discord.Embed(
        title="🎬 Goal of the Week",
        description=(
            f"🏆 **{_goal_title(winner)}** wins with **{votes}** vote{'s' if votes != 1 else ''}!\n"
            f"[Watch it again]({winner['url']}) · entered by {winner['user_name']}\n\n"
            "This week's vote is open: enter yours with `/goal-submit`."
        ),
        color=discord.Color.purple(),
    )
    await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
    state.mark("goal_weeks_announced", key)
    return True


async def post_on_this_day_if_due(bot: "EFootballBot", now: Optional[datetime] = None) -> bool:
    """Posts one on-this-day moment per day, in the evening, when there is one."""
    now = now or datetime.now()
    if now.hour < ON_THIS_DAY_POST_HOUR:
        return False
    day = now.strftime("%Y-%m-%d")
    state = EngagementState(data_dir_for(bot.excel_manager))
    if state.done("on_this_day_posted", day):
        return False
    moment = find_on_this_day(await bot.excel_manager.get_all_matches(), today=now)
    if moment is None:
        state.mark("on_this_day_posted", day)
        return False
    channel = await _announcement_channel(bot)
    if channel is None:
        return False
    embed = discord.Embed(title="📅 On This Day", description=moment["text"], color=discord.Color.teal())
    embed.set_footer(text=f"Match {moment['match'].match_id}")
    await channel.send(embed=embed)
    state.mark("on_this_day_posted", day)
    return True


async def run_engagement_automation(bot: "EFootballBot", now: Optional[datetime] = None) -> None:
    for job in (announce_season_if_due, announce_goal_of_week_if_due, post_on_this_day_if_due):
        try:
            await job(bot, now)
        except Exception as exc:
            LOGGER.warning("Automatic post %s failed: %s", job.__name__, exc)
