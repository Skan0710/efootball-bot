"""Discord slash commands, interactive views, and modals for eFootball bot."""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

import aiohttp
import discord
from discord import app_commands

import engagement
from config import BotConfig
from excel_manager import ExcelManager
from models import (
    LeaderboardCategory,
    MatchRecord,
    MatchResult,
    OCRPlayerCandidate,
    PlayerStat,
    canonicalize_player_name,
    registered_players,
)
from ocr import extract_player_stats_from_screenshot, validate_image_file
from predictions_manager import PredictionsManager
from stats import (
    calculate_best_teams,
    calculate_duo_card_stats,
    calculate_hall_of_fame,
    calculate_head_to_head,
    calculate_match_badges,
    calculate_match_motm_and_milestones,
    calculate_match_stat_facts,
    calculate_player_aggregates,
    calculate_player_card_stats,
    calculate_player_chemistry,
    calculate_player_form,
    calculate_player_rivalry,
    calculate_player_tierlist,
    calculate_player_trophies,
    calculate_potm_rankings,
    calculate_potw_rankings,
    calculate_session_recap,
    calculate_special_card_stats,
    calculate_squad_lineup,
    calculate_captain_head_to_head,
    calculate_team_leader_aggregates,
    compute_player_card_ovr,
    detect_hall_of_fame_overwrites,
    extract_match_scores,
    generate_fair_teams,
)
from visuals import (
    render_compare_chart,
    render_duo_card,
    render_fc27_card,
    render_form_chart,
    render_match_summary_card,
    render_squad_pitch,
    render_tierlist_card,
)

LOGGER = logging.getLogger("efootball_bot.commands")

PREDICTIONS_MANAGER = PredictionsManager()

# In-memory store of recent image hashes to prevent accidental duplicate submissions
RECENT_IMAGE_HASHES: set[str] = set()


def compute_file_sha256(file_path: Path) -> str:
    """Computes SHA-256 hex digest of a file."""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


async def download_image_source(
    attachment: Optional[discord.Attachment],
    url: Optional[str],
    dest_path: Path,
    max_bytes: int,
) -> Tuple[bool, Optional[str]]:
    """Saves an uploaded/pasted attachment or downloads an image from a URL."""
    if attachment is not None:
        if attachment.size > max_bytes:
            return False, f"Image size exceeds limit of {max_bytes / (1024 * 1024):.1f} MB."
        await attachment.save(dest_path)
        return validate_image_file(dest_path, max_bytes=max_bytes)

    if url is not None and url.strip():
        clean_url = url.strip()
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(clean_url) as resp:
                    if resp.status != 200:
                        return False, f"Failed to download image from URL (HTTP status {resp.status})."
                    content_length = resp.headers.get("Content-Length")
                    if content_length and int(content_length) > max_bytes:
                        return False, f"Remote image exceeds limit of {max_bytes / (1024 * 1024):.1f} MB."
                    data = await resp.read()
                    if len(data) > max_bytes:
                        return False, f"Remote image exceeds limit of {max_bytes / (1024 * 1024):.1f} MB."
                    dest_path.write_bytes(data)
            return validate_image_file(dest_path, max_bytes=max_bytes)
        except Exception as exc:
            LOGGER.error("Error downloading image from URL %s: %s", clean_url, exc)
            return False, f"Could not download image from URL: {exc}"

    return False, "No image attachment or URL was provided."


def check_guild_and_channel(interaction: discord.Interaction, config: BotConfig) -> Optional[str]:
    """Validates that interaction originated from configured guild and allowed channel."""
    if interaction.guild_id != config.guild_id:
        return f"This bot is restricted to server ID `{config.guild_id}`."
    if config.allowed_channel_id and interaction.channel_id != config.allowed_channel_id:
        return f"Commands are restricted to <#{config.allowed_channel_id}>."
    return None


def is_member_admin(member: object, config: BotConfig) -> bool:
    """Checks whether a guild member has administrator permission or the configured admin role."""
    if not isinstance(member, discord.Member):
        return False

    if member.guild_permissions.administrator:
        return True

    if config.admin_role_id:
        return any(role.id == config.admin_role_id for role in member.roles)

    return False


def is_user_admin(interaction: discord.Interaction, config: BotConfig) -> bool:
    """Checks whether the user has administrator permission or the configured admin role."""
    if not interaction.guild:
        return False
    return is_member_admin(interaction.user, config)


def parse_players_from_team_param(team_param: Optional[str]) -> List[str]:
    """Parses player names if user provided a string like 'S1 and S2', 'S1 & S2', 'S1, S2'."""
    if not team_param:
        return []
    s = team_param.strip()
    if s.lower() in ("home", "away", "opponent", "opponents", "none", "xi", "team"):
        return []
    parts = re.split(r"\s+(?:and|&|\+)\s*|,\s*", s, flags=re.IGNORECASE)
    return [canonicalize_player_name(p.strip()) for p in parts if p.strip()]


def extract_match_teams_and_scores(match: MatchRecord) -> Tuple[str, str, int, int]:
    """Extracts home team name, away team name, home score, and away score from a match record."""
    win_stats = [p for p in match.player_stats if p.result in (MatchResult.WIN, MatchResult.HOME_WIN)]
    loss_stats = [p for p in match.player_stats if p.result in (MatchResult.LOSS, MatchResult.AWAY_WIN)]
    draw_stats = [p for p in match.player_stats if p.result == MatchResult.DRAW]

    win_players = [canonicalize_player_name(p.player) for p in win_stats]
    loss_players = [canonicalize_player_name(p.player) for p in loss_stats]
    win_goals = sum(p.goals for p in win_stats)
    loss_goals = sum(p.goals for p in loss_stats)

    note_left: Optional[str] = None
    note_right: Optional[str] = None
    h_score: Optional[int] = None
    a_score: Optional[int] = None

    if match.notes:
        score_match = re.match(
            r"^\s*(?:Score:\s*)?(?P<left>.+?)\s+(?P<hs>\d+)\s*-\s*(?P<as>\d+)\s+(?P<right>.+?)(?:\s*\([^)]*\))?\s*$",
            match.notes.strip(),
            flags=re.IGNORECASE,
        )
        if score_match:
            note_left = score_match.group("left").strip()
            note_right = score_match.group("right").strip()
            h_score = int(score_match.group("hs"))
            a_score = int(score_match.group("as"))

    if match.result in (MatchResult.AWAY_WIN, MatchResult.LOSS):
        home_players = loss_players
        away_players = win_players
        if h_score is None or a_score is None:
            h_score, a_score = loss_goals, win_goals
    else:
        home_players = win_players
        away_players = loss_players
        if h_score is None or a_score is None:
            if draw_stats and not win_stats and not loss_stats:
                h_score, a_score = 0, 0
            else:
                h_score, a_score = win_goals, loss_goals

    parsed_left = parse_players_from_team_param(note_left)
    parsed_right = parse_players_from_team_param(note_right)

    home_str = " & ".join(home_players or parsed_left) or (note_left or "Home")
    away_str = " & ".join(away_players or parsed_right) or (note_right or "Away")

    if draw_stats and not home_players and not away_players and not parsed_left and not parsed_right:
        all_draw = [canonicalize_player_name(p.player) for p in draw_stats]
        mid = max(1, len(all_draw) // 2)
        home_str = " & ".join(all_draw[:mid]) or "Home"
        away_str = " & ".join(all_draw[mid:]) or "Away"

    return home_str, away_str, h_score if h_score is not None else 0, a_score if a_score is not None else 0


def format_match_scoreline(match: MatchRecord) -> str:
    """Formats a match record showing only team players and score (no match ID or metadata)."""
    home_str, away_str, h_score, a_score = extract_match_teams_and_scores(match)
    return f"**{home_str}** {h_score} - {a_score} **{away_str}**"


def build_latest_match_embed(
    match: MatchRecord,
    title_prefix: str = "⚽ Latest Match",
    color: Optional[discord.Color] = None,
) -> discord.Embed:
    """Builds a rich embed displaying detailed match information, scoreline, and player contributions."""
    scoreline = format_match_scoreline(match)
    embed_color = color if color is not None else discord.Color.blue()

    embed = discord.Embed(
        title=f"{title_prefix} — ID: {match.match_id}",
        description=f"### {scoreline}\n**Outcome:** {match.result.value}",
        color=embed_color,
        timestamp=datetime.now(),
    )

    embed.add_field(name="🆔 Match ID", value=f"`{match.match_id}`", inline=True)
    embed.add_field(name="👤 Added By", value=match.submitted_by or "Unknown", inline=True)
    embed.add_field(name="⏰ Time / Date", value=match.date or "N/A", inline=True)

    win_stats = [p for p in match.player_stats if p.result in (MatchResult.WIN, MatchResult.HOME_WIN)]
    loss_stats = [p for p in match.player_stats if p.result in (MatchResult.LOSS, MatchResult.AWAY_WIN)]
    draw_stats = [p for p in match.player_stats if p.result == MatchResult.DRAW]

    def _format_player_stat(p: PlayerStat) -> str:
        return f"• **{p.player}**: ⚽ **{p.goals}** goal(s) | 🎯 **{p.assists}** assist(s)"

    if win_stats and loss_stats:
        win_lines = "\n".join(_format_player_stat(p) for p in win_stats)
        loss_lines = "\n".join(_format_player_stat(p) for p in loss_stats)
        embed.add_field(name=f"🏆 Winning Side ({len(win_stats)} players)", value=win_lines, inline=False)
        embed.add_field(name=f"💔 Defeated Side ({len(loss_stats)} players)", value=loss_lines, inline=False)
    elif draw_stats:
        draw_lines = "\n".join(_format_player_stat(p) for p in draw_stats)
        embed.add_field(name=f"🤝 Draw Side ({len(draw_stats)} players)", value=draw_lines, inline=False)
    elif match.player_stats:
        stat_lines = "\n".join(_format_player_stat(p) for p in match.player_stats)
        embed.add_field(name=f"👥 Players ({len(match.player_stats)})", value=stat_lines, inline=False)
    else:
        embed.add_field(name="👥 Players", value="*No player statistics recorded for this match.*", inline=False)

    if match.notes and not match.notes.strip().lower().startswith("score:"):
        embed.add_field(name="📝 Notes", value=match.notes, inline=False)

    badges = calculate_match_badges(match)
    if badges:
        embed.add_field(name="🏷️ Match Badges", value="\n".join(badges), inline=False)

    embed.set_footer(text="eFootball Co-op Statistics • /latest-match | /delete-latest")
    return embed


HELP_COMMANDS = [
    # Match Logging
    {"name": "/add-match-image", "category": "Match Logging", "desc": "Submit post-match screenshot(s) for automatic OCR score & player stats extraction."},
    {"name": "/add-match-text", "category": "Match Logging", "desc": "Type each player's Name, Goals, Assists; the score, result and team names are worked out for you."},
    {"name": "/edit-match", "category": "Match Logging", "desc": "Edit an existing match's scores, players, goals, assists, or outcome."},
    {"name": "/delete-match", "category": "Match Logging", "desc": "Permanently delete a specific match record by ID."},
    {"name": "/delete-latest", "category": "Match Logging", "desc": "Permanently delete the latest recorded match (Requires admin password)."},
    {"name": "/delete-all", "category": "Match Logging", "desc": "Wipe all matches and statistics from the workbook (Requires admin password)."},

    # Matches & Matchday
    {"name": "/matches [limit]", "category": "Match History", "desc": "View recent co-op match history and unique match IDs."},
    {"name": "/latest-match", "category": "Match History", "desc": "View detailed lineup, scoreline, and player contributions for latest match."},
    {"name": "/highlights <match_id>", "category": "Match History", "desc": "Generate and display the visual scoreboard banner card for any match ID."},
    {"name": "/recap", "category": "Match History", "desc": "View a comprehensive recap of today's matches, session MVP, and performance trends."},
    {"name": "/pundit [match_id]", "category": "Match History", "desc": "Get an AI commentary desk review (Drury praise, Keane roast & locker room banter)."},

    # Player Profiles & Chemistry
    {"name": "/record <player>", "category": "Player Profiles", "desc": "View all-time career statistics, win rates, clean sheets, and averages."},
    {"name": "/individual-record <player>", "category": "Player Profiles", "desc": "Browse all matches played by a player with their goal contributions & match IDs (5 per page)."},
    {"name": "/wrapped <player> [season]", "category": "Player Profiles", "desc": "Animated recap of a player's season: record, best match, partner, nemesis, rank."},
    {"name": "/card <player>", "category": "Player Profiles", "desc": "Generate an EA FC 27-style FUT player card image with realistic OVR & face stats."},
    {"name": "/form <player>", "category": "Player Profiles", "desc": "Check recent 5-match form rating, streaks, and match-by-match trajectory."},
    {"name": "/trophies <player>", "category": "Player Profiles", "desc": "View unlockable career achievements, badges, and milestones."},
    {"name": "/chemistry <player>", "category": "Player Profiles", "desc": "Find player's best partner, cursed duo, kryptonite, and favorite opponent."},
    {"name": "/duo-card <p1> <p2>", "category": "Player Profiles", "desc": "Generate an EA FC Dynamic Duo dual card showcasing partner synergy."},
    {"name": "/compare <p1> <p2>", "category": "Player Profiles", "desc": "Side-by-side career statistics comparison of two players."},
    {"name": "/h2h <p1> <p2>", "category": "Player Profiles", "desc": "Head-to-head rivalry comparison and duo partnership record."},
    {"name": "/rivalry <p1> <p2>", "category": "Player Profiles", "desc": "Grudge match record when two players clashed on opposing teams."},

    # Leaderboards & Rankings
    {"name": "/leaderboard [stat]", "category": "Leaderboards", "desc": "Combined server rankings for goals, assists, G/A, wins, clean sheets, and rating."},
    {"name": "/2v2leaderboard [stat]", "category": "Leaderboards", "desc": "2v2-only rankings (4-player matches) across all leaderboard categories."},
    {"name": "/3v3leaderboard [stat]", "category": "Leaderboards", "desc": "3v3-only rankings (6-player matches) across all leaderboard categories."},
    {"name": "/leaders", "category": "Leaderboards", "desc": "Snapshot of the #1 ranked player in every statistical category."},
    {"name": "/tierlist", "category": "Leaderboards", "desc": "Display a visual tier list (S/A/B/C) ranking all server players."},
    {"name": "/hall-of-fame", "category": "Leaderboards", "desc": "View all-time club records, biggest wins, and single-match records."},
    {"name": "/potw", "category": "Leaderboards", "desc": "Show Player of the Week ranking and form (Monday–Sunday)."},
    {"name": "/potm", "category": "Leaderboards", "desc": "Show Player of the Month ranking and form."},
    {"name": "/best-team", "category": "Leaderboards", "desc": "Teammate duo partnerships ranked by most co-op wins together."},
    {"name": "/best-team-leader", "category": "Leaderboards", "desc": "Captains & Team Leaders leaderboard ranked by most wins as leader."},
    {"name": "/captain-h2h <c1> <c2>", "category": "Leaderboards", "desc": "Managerial rivalry stats between two team captains."},
    {"name": "/season [season]", "category": "Leaderboards", "desc": "Monthly season table, time left, and the champion card for finished seasons."},
    {"name": "/champions", "category": "Leaderboards", "desc": "Every season champion so far and how many titles each player has."},
    {"name": "/teammates", "category": "Leaderboards", "desc": "List all registered teammates and their aggregate totals."},
    {"name": "/who-beats-who", "category": "Leaderboards", "desc": "Grid of every player's record against every other player."},
    {"name": "/clutch", "category": "Leaderboards", "desc": "Records in matches decided by a single goal."},
    {"name": "/race [season] [stat]", "category": "Leaderboards", "desc": "Animated race for goals and assists through a month."},
    {"name": "/awards [season]", "category": "Leaderboards", "desc": "Golden Boot, Best Playmaker, Duo, Defence and Worst Excuse for a month."},

    # Tactics & Predictions
    {"name": "/fair-teams [p1..p6]", "category": "Tactics & Predictions", "desc": "Split 4, 5, or 6 players into mathematically balanced co-op teams."},
    {"name": "/squad", "category": "Tactics & Predictions", "desc": "Display starting lineup and tactical pitch view of the co-op squad."},
    {"name": "/totw", "category": "Tactics & Predictions", "desc": "Display Team of the Week tactical pitch lineup."},
    {"name": "/predict <outcome> [score]", "category": "Tactics & Predictions", "desc": "Predict the outcome and exact score of the upcoming match."},
    {"name": "/predictions-leaderboard", "category": "Tactics & Predictions", "desc": "View matchday predictions leaderboard standings and points."},
    {"name": "/kickoff <home> <away> [lock_minutes]", "category": "Tactics & Predictions", "desc": "Set the teams for the next match and open predictions until kickoff."},
    {"name": "/kickoff-cancel", "category": "Tactics & Predictions", "desc": "Cancel the open kickoff and void its picks (creator or admin)."},

    # Utilities
    {"name": "/help [category]", "category": "Utilities", "desc": "Browse this interactive command directory (5 commands per page)."},
    {"name": "/say [message] [reply_to]", "category": "Utilities", "desc": "Send a message in the channel as the bot (Server Admin only)."},
    {"name": "/backup", "category": "Utilities", "desc": "Download a copy of the match workbook (Server Admin only)."},
    {"name": "/add-player <name>", "category": "Utilities", "desc": "Register a new player (Server Admin only)."},
    {"name": "/alias <nickname> [player]", "category": "Utilities", "desc": "Link a gamertag to a player, or remove one you added (Server Admin only)."},

    # Fun & Community
    {"name": "/excuse [excuse] [preset]", "category": "Fun & Community", "desc": "File your excuse for the latest match."},
    {"name": "/excuse-wall [scope]", "category": "Fun & Community", "desc": "See the excuses and vote for the worst one."},
    {"name": "/goal-submit <clip> [description] [scorer]", "category": "Fun & Community", "desc": "Enter a goal clip for this week's Goal of the Week."},
    {"name": "/goal-of-the-week [week]", "category": "Fun & Community", "desc": "Watch this week's goal entries and vote for the best."},
    {"name": "/onthisday", "category": "Fun & Community", "desc": "The best performance on this date in an earlier month."},
    {"name": "/year-review [year]", "category": "Fun & Community", "desc": "The whole group's year in one recap."},
    {"name": "/ask <question> [as_player]", "category": "Fun & Community", "desc": "Ask a stats question in plain English, e.g. 'who do I win most with?'"},
]


HELP_CATEGORY_ALIASES = {
    "logging": "match logging",
    "matches": "match history",
    "players": "player profiles",
    "leaderboards": "leaderboards",
    "tactics": "tactics & predictions",
    "utility": "utilities",
    "fun": "fun & community",
}


def filter_help_commands(
    commands_list: Optional[List[dict]] = None,
    category: Optional[str] = None,
) -> List[dict]:
    """Filters HELP_COMMANDS by category choice key or substring."""
    raw_list = commands_list if commands_list is not None else HELP_COMMANDS
    raw_cat = category.value if hasattr(category, "value") else category
    cat_key = (raw_cat or "all").lower().strip()
    if cat_key == "all":
        return list(raw_list)

    target = HELP_CATEGORY_ALIASES.get(cat_key, cat_key.rstrip("s"))
    filtered = [c for c in raw_list if target in c["category"].lower() or cat_key in c["category"].lower()]
    return filtered if filtered else list(raw_list)


def build_help_page_embed(
    commands_list: Optional[List[dict]] = None,
    page_index: int = 0,
    page_size: int = 5,
    category: Optional[str] = None,
) -> discord.Embed:
    """Builds an enhanced, spaced 5-commands-per-page guide embed for /help."""
    filtered = filter_help_commands(commands_list, category)

    total_cmds = len(filtered)
    total_pages = max(1, (total_cmds + page_size - 1) // page_size)
    bounded_page = max(0, min(page_index, total_pages - 1))
    start_idx = bounded_page * page_size
    end_idx = min(start_idx + page_size, total_cmds)
    page_items = filtered[start_idx:end_idx]

    embed = discord.Embed(
        title="📖 eFootball Bot — Command Guide",
        description="Below are the available slash commands with syntax and explanations.\nUse the buttons below to browse through pages (5 commands per page).",
        color=discord.Color.gold(),
        timestamp=datetime.now(),
    )

    blocks = []
    for offset, cmd in enumerate(page_items, start=start_idx + 1):
        block = (
            f"**#{offset}. `{cmd['name']}`**  •  `{cmd['category']}`\n"
            f"   └ {cmd['desc']}"
        )
        blocks.append(block)

    formatted = "\n\n───────────────────────────────\n\n".join(blocks) if blocks else "*No commands found.*"
    embed.add_field(
        name=f"⚡ Commands (Showing {start_idx + 1}–{end_idx} of {total_cmds})",
        value=formatted,
        inline=False,
    )

    embed.set_footer(text=f"Page {bounded_page + 1} of {total_pages} • 5 commands per page • eFootball Bot")
    return embed


class HelpPaginationView(discord.ui.View):
    """Interactive pagination controls for /help (5 commands per page)."""

    def __init__(
        self,
        commands_list: List[dict],
        author_id: int,
        page_size: int = 5,
        timeout: float = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.commands_list = commands_list
        self.author_id = author_id
        self.page_size = page_size
        self.current_page = 0
        self.total_pages = max(1, (len(self.commands_list) + page_size - 1) // page_size)
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.prev_button.disabled = (self.current_page == 0)
        self.next_button.disabled = (self.current_page >= self.total_pages - 1)
        self.page_indicator.label = f"Page {self.current_page + 1}/{self.total_pages}"

    def build_current_page_embed(self) -> discord.Embed:
        return build_help_page_embed(
            commands_list=self.commands_list,
            page_index=self.current_page,
            page_size=self.page_size,
        )

    @discord.ui.button(label="◀ Prev", style=discord.ButtonStyle.secondary, custom_id="help_prev")
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("❌ Only the command invoker can change pages.", ephemeral=True)
            return
        if self.current_page > 0:
            self.current_page -= 1
            self._update_buttons()
            await interaction.response.edit_message(embed=self.build_current_page_embed(), view=self)

    @discord.ui.button(label="Page 1/1", style=discord.ButtonStyle.primary, disabled=True, custom_id="help_page")
    async def page_indicator(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        pass

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary, custom_id="help_next")
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("❌ Only the command invoker can change pages.", ephemeral=True)
            return
        if self.current_page < self.total_pages - 1:
            self.current_page += 1
            self._update_buttons()
            await interaction.response.edit_message(embed=self.build_current_page_embed(), view=self)


def build_individual_record_page_embed(
    player: str,
    all_player_matches: List[Tuple[MatchRecord, PlayerStat]],
    page_index: int = 0,
    page_size: int = 5,
) -> discord.Embed:
    """Builds a beautifully spaced, clean 5-match page embed for /individual-record."""
    total_matches = len(all_player_matches)
    total_goals = sum(p.goals for _, p in all_player_matches)
    total_assists = sum(p.assists for _, p in all_player_matches)
    total_ga = total_goals + total_assists
    wins = sum(1 for _, p in all_player_matches if p.result in (MatchResult.WIN, MatchResult.HOME_WIN))
    losses = sum(1 for _, p in all_player_matches if p.result in (MatchResult.LOSS, MatchResult.AWAY_WIN))
    draws = sum(1 for _, p in all_player_matches if p.result == MatchResult.DRAW)
    win_rate = (wins / total_matches * 100.0) if total_matches > 0 else 0.0

    total_pages = max(1, (total_matches + page_size - 1) // page_size)
    bounded_page = max(0, min(page_index, total_pages - 1))
    start_idx = bounded_page * page_size
    end_idx = min(start_idx + page_size, total_matches)
    page_matches = all_player_matches[start_idx:end_idx]

    embed = discord.Embed(
        title=f"Match History — {player}",
        color=discord.Color.blue(),
        timestamp=datetime.now(),
    )

    career_summary = (
        f"Matches: **{total_matches}**\n"
        f"Record: **{wins}W - {draws}D - {losses}L** ({win_rate:.1f}% Win Rate)\n"
        f"Goals: **{total_goals}**, Assists: **{total_assists}** = 🌟 **{total_ga} G/A**"
    )
    embed.add_field(name="Career Overview", value=career_summary, inline=False)

    for offset, (match, stat) in enumerate(page_matches, start=start_idx + 1):
        outcome_tag = (
            "🟢 Win" if stat.result in (MatchResult.WIN, MatchResult.HOME_WIN)
            else ("🔴 Loss" if stat.result in (MatchResult.LOSS, MatchResult.AWAY_WIN) else "🟡 Draw")
        )
        scoreline = format_match_scoreline(match)
        g_word = "Goal" if stat.goals == 1 else "Goals"
        a_word = "Assist" if stat.assists == 1 else "Assists"
        ga_total = stat.goals + stat.assists

        embed.add_field(
            name=f"{offset}. {outcome_tag} : {match.match_id}",
            value=f"{scoreline}\n{stat.goals} {g_word}, {stat.assists} {a_word} = 🌟 {ga_total} G/A",
            inline=False,
        )

    embed.set_footer(text=f"Page {bounded_page + 1} of {total_pages} • Only visible to you")
    return embed


class IndividualRecordPaginationView(discord.ui.View):
    """Interactive pagination controls for /individual-record (5 matches per page)."""

    def __init__(
        self,
        player: str,
        player_matches: List[Tuple[MatchRecord, PlayerStat]],
        author_id: int,
        page_size: int = 5,
        timeout: float = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.player = player
        self.player_matches = list(reversed(player_matches))  # Newest first
        self.author_id = author_id
        self.page_size = page_size
        self.current_page = 0
        self.total_pages = max(1, (len(self.player_matches) + page_size - 1) // page_size)
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.prev_button.disabled = (self.current_page == 0)
        self.next_button.disabled = (self.current_page >= self.total_pages - 1)
        self.page_indicator.label = f"Page {self.current_page + 1}/{self.total_pages}"

    def build_current_page_embed(self) -> discord.Embed:
        return build_individual_record_page_embed(
            self.player,
            self.player_matches,
            page_index=self.current_page,
            page_size=self.page_size,
        )

    @discord.ui.button(label="◀ Prev", style=discord.ButtonStyle.secondary, custom_id="indiv_prev")
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("❌ Only the command invoker can change pages.", ephemeral=True)
            return
        if self.current_page > 0:
            self.current_page -= 1
            self._update_buttons()
            await interaction.response.edit_message(embed=self.build_current_page_embed(), view=self)

    @discord.ui.button(label="Page 1/1", style=discord.ButtonStyle.primary, disabled=True, custom_id="indiv_page")
    async def page_indicator(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        pass

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary, custom_id="indiv_next")
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("❌ Only the command invoker can change pages.", ephemeral=True)
            return
        if self.current_page < self.total_pages - 1:
            self.current_page += 1
            self._update_buttons()
            await interaction.response.edit_message(embed=self.build_current_page_embed(), view=self)


def build_match_highlights_embed(match: MatchRecord) -> discord.Embed:
    """Builds a comprehensive match highlights embed showing full match statistics, lineup, and top performer."""
    scoreline = format_match_scoreline(match)
    color = (
        discord.Color.green()
        if match.result in (MatchResult.HOME_WIN, MatchResult.WIN)
        else (discord.Color.red() if match.result in (MatchResult.AWAY_WIN, MatchResult.LOSS) else discord.Color.gold())
    )

    embed = discord.Embed(
        title=f"🌟 Match Highlights — ID: {match.match_id}",
        description=f"### {scoreline}\n**Outcome:** {match.result.value}",
        color=color,
        timestamp=datetime.now(),
    )

    embed.add_field(name="🆔 Match ID", value=f"`{match.match_id}`", inline=True)
    embed.add_field(name="📅 Date & Time", value=match.date or "N/A", inline=True)
    embed.add_field(name="👤 Recorded By", value=match.submitted_by or "Unknown", inline=True)

    win_stats = [p for p in match.player_stats if p.result in (MatchResult.WIN, MatchResult.HOME_WIN)]
    loss_stats = [p for p in match.player_stats if p.result in (MatchResult.LOSS, MatchResult.AWAY_WIN)]
    draw_stats = [p for p in match.player_stats if p.result == MatchResult.DRAW]

    def _format_player_stat(p: PlayerStat) -> str:
        ga = p.goals + p.assists
        return f"• **{p.player}**: ⚽ **{p.goals}**G | 🎯 **{p.assists}**A | 🌟 **{ga}** G/A"

    if win_stats and loss_stats:
        win_lines = "\n".join(_format_player_stat(p) for p in win_stats)
        loss_lines = "\n".join(_format_player_stat(p) for p in loss_stats)
        embed.add_field(name=f"🏆 Winning Side ({len(win_stats)} players)", value=win_lines, inline=False)
        embed.add_field(name=f"💔 Defeated Side ({len(loss_stats)} players)", value=loss_lines, inline=False)
    elif draw_stats:
        draw_lines = "\n".join(_format_player_stat(p) for p in draw_stats)
        embed.add_field(name=f"🤝 Draw Side ({len(draw_stats)} players)", value=draw_lines, inline=False)
    elif match.player_stats:
        stat_lines = "\n".join(_format_player_stat(p) for p in match.player_stats)
        embed.add_field(name=f"👥 Players ({len(match.player_stats)})", value=stat_lines, inline=False)
    else:
        embed.add_field(name="👥 Players", value="*No player statistics recorded.*", inline=False)

    # Top Performer / Match MVP
    if match.player_stats:
        best_performer = max(match.player_stats, key=lambda p: (p.goals + p.assists, p.goals))
        best_ga = best_performer.goals + best_performer.assists
        embed.add_field(
            name="⭐ Match MVP",
            value=f"**{best_performer.player}** — ⚽ **{best_performer.goals}**G | 🎯 **{best_performer.assists}**A (**{best_ga}** G/A)",
            inline=False,
        )

    if match.notes and not match.notes.strip().lower().startswith("score:"):
        embed.add_field(name="📝 Notes", value=match.notes, inline=False)

    embed.set_footer(text="eFootball Bot • Match Highlights • Use /matches to browse all games")
    return embed


def build_preview_embed(
    candidates: List[OCRPlayerCandidate],
    result: MatchResult,
    home_team: str = "Home",
    away_team: str = "Away",
    home_score: Optional[int] = None,
    away_score: Optional[int] = None,
    away_candidates: Optional[List[OCRPlayerCandidate]] = None,
    error_note: Optional[str] = None,
) -> discord.Embed:
    """Builds the ephemeral verification embed for post-match statistics."""
    color = (
        discord.Color.green()
        if result in (MatchResult.HOME_WIN, MatchResult.WIN)
        else (discord.Color.red() if result in (MatchResult.AWAY_WIN, MatchResult.LOSS) else discord.Color.gold())
    )

    h_display = home_score if home_score is not None else (sum(c.goals for c in candidates) if candidates else 0)
    a_display = (
        away_score
        if away_score is not None
        else (sum(a.goals for a in (away_candidates or [])) if away_candidates else 0)
    )

    title_score = f" ({h_display} - {a_display})"
    embed = discord.Embed(
        title=f"Match Preview — Result: {result.value}{title_score}",
        description=(
            "Please review the extracted player stats below.\n"
            "Click **Confirm & Save** to persist, **Edit Stats** to make corrections, or **Cancel**."
        ),
        color=color,
        timestamp=datetime.now(),
    )

    # Determine team outcome tags
    if result in (MatchResult.HOME_WIN, MatchResult.WIN):
        h_tag = "WIN 🏆"
        a_tag = "LOSS ❌"
    elif result in (MatchResult.AWAY_WIN, MatchResult.LOSS):
        h_tag = "LOSS ❌"
        a_tag = "WIN 🏆"
    else:
        h_tag = "DRAW 🤝"
        a_tag = "DRAW 🤝"

    # Team names can be every player's name joined together: keep within Discord's field limits
    embed.add_field(
        name="🏟️ Match Overview",
        value=(
            f"🏠 **{home_team}** ({h_tag}): `{h_display}`\n"
            f"✈️ **{away_team}** ({a_tag}): `{a_display}`\n"
            f"🏆 **Overall Outcome:** **{result.value}**"
        )[:1024],
        inline=False,
    )

    # 1. Home Team Players
    if candidates:
        home_lines = [f"⚽ **{c.player}** — Goals: `{c.goals}` | Assists: `{c.assists}`" for c in candidates]
        embed.add_field(
            name=f"🏠 {home_team} Players ({h_tag})"[:256],
            value="\n".join(home_lines),
            inline=False,
        )
    else:
        embed.add_field(
            name=f"🏠 {home_team} Players ({h_tag})"[:256],
            value="*No players detected. Click **Edit Stats** to add manually.*",
            inline=False,
        )

    # 2. Away Team Players
    if away_candidates:
        away_lines = [f"✈️ **{a.player}** — Goals: `{a.goals}` | Assists: `{a.assists}`" for a in away_candidates]
        embed.add_field(
            name=f"✈️ {away_team} Players ({a_tag})"[:256],
            value="\n".join(away_lines),
            inline=False,
        )

    if error_note:
        embed.add_field(
            name="⚠️ OCR Notice",
            value=error_note[:1024],
            inline=False,
        )

    embed.set_footer(text="Only the submitting user can interact with these controls.")
    return embed


def build_hall_of_fame_embed(
    hof: dict,
    new_entries: Optional[List[str]] = None,
) -> discord.Embed:
    """Builds a polished Discord embed representing all-time Hall of Fame records."""
    margin_lines = [format_match_scoreline(m) for m, _, _ in hof["biggest_margin_matches"][:3]]
    total_lines = [format_match_scoreline(m) for m, _, _ in hof["highest_total_matches"][:3]]
    clean_lines = [format_match_scoreline(m) for m, _, _ in reversed(hof["clean_sheets"])][:3]

    sections = [
        f"🔥 **Biggest Win Margin (+{hof['biggest_margin']} goals)**\n" + "\n".join(margin_lines),
        f"🎯 **Highest-Scoring Match ({hof['highest_total']} total goals)**\n" + "\n".join(total_lines),
        f"⚽ **Most Goals in One Match ({hof['max_single_goals']} goals)**\n"
        + ", ".join(f"**{p}**" for p in hof["max_single_goals_players"]),
        f"🅰️ **Most Assists in One Match ({hof['max_single_assists']} assists)**\n"
        + ", ".join(f"**{p}**" for p in hof["max_single_assists_players"]),
        f"🌟 **Most G/A in One Match ({hof['max_single_ga']} G/A)**\n"
        + ", ".join(f"**{p}**" for p in hof["max_single_ga_players"]),
    ]

    if hof["best_win_streak"] > 0:
        sections.append(
            f"🚀 **Longest Win Streak ({hof['best_win_streak']} wins in a row)**\n"
            + ", ".join(f"**{p}**" for p in hof["best_win_streak_players"])
        )

    if clean_lines:
        sections.append(
            f"🧤 **Clean Sheet Victories ({len(hof['clean_sheets'])} total)**\n" + "\n".join(clean_lines)
        )

    career_bits = []
    if hof["top_scorer"]:
        career_bits.append(f"Top Scorer: **{hof['top_scorer'].player}** ({hof['top_scorer'].goals}G)")
    if hof["top_assister"]:
        career_bits.append(f"Playmaker: **{hof['top_assister'].player}** ({hof['top_assister'].assists}A)")
    if hof["hattrick_king"] and hof["hattrick_king"].hattricks > 0:
        career_bits.append(f"Hattrick King: **{hof['hattrick_king'].player}** ({hof['hattrick_king'].hattricks})")
    if career_bits:
        sections.append("👑 **All-Time Legends**\n" + " · ".join(career_bits))

    desc_parts = []
    if new_entries:
        desc_parts.append(
            "🚨 **NEW ALL-TIME RECORD OVERWRITTEN!**\n"
            + "\n".join(f"• {e}" for e in new_entries)
            + "\n\n━━━━━━━━━━━━━━━━━━━━━━"
        )
    desc_parts.append("\n\n".join(sections))

    title = "🏛️ eFootball Co-op Hall of Fame"
    if new_entries:
        title += " — New Entry Added!"

    embed = discord.Embed(
        title=title,
        description="\n\n".join(desc_parts),
        color=discord.Color.gold(),
        timestamp=datetime.now(),
    )
    embed.set_footer(text=f"Computed across {hof['total_matches']} all-time matches")
    return embed


def parse_modal_candidate_lines(
    text: str, prefix: str = ""
) -> Tuple[List[OCRPlayerCandidate], List[str]]:
    """Helper to parse multi-line comma-separated player, goals, assists text."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    candidates: List[OCRPlayerCandidate] = []
    errors: List[str] = []

    for line_num, line in enumerate(lines, start=1):
        parts = [p.strip() for p in line.split(",")]
        label = f"{prefix} Line {line_num}" if prefix else f"Line {line_num}"
        if len(parts) != 3:
            errors.append(f"{label}: Expected 'Player, Goals, Assists', got '{line}'")
            continue

        name, goals_str, assists_str = parts
        name = canonicalize_player_name(name)
        if not name:
            errors.append(f"{label}: Player name cannot be empty.")
            continue

        try:
            goals = int(goals_str)
            assists = int(assists_str)
            if goals < 0 or assists < 0:
                errors.append(f"{label}: Goals and assists cannot be negative.")
                continue
        except ValueError:
            errors.append(f"{label}: Goals and assists must be whole numbers.")
            continue

        candidates.append(
            OCRPlayerCandidate(player=name, goals=goals, assists=assists, confidence_note="Manual entry")
        )

    return candidates, errors


def _file_slug(name: str) -> str:
    """A player name made safe for an attachment filename: Discord renames files with spaces."""
    return re.sub(r"[^a-zA-Z0-9_-]", "", name) or "player"


def duplicate_player_error(candidates: List[OCRPlayerCandidate]) -> Optional[str]:
    """A message if the same player is listed twice in one match, which would count them twice."""
    seen: set = set()
    for c in candidates:
        key = c.player.strip().lower()
        if key in seen:
            return f"**{c.player}** is listed more than once. Each player can only appear once in a match."
        seen.add(key)
    return None


def _side(result: MatchResult) -> str:
    if result in (MatchResult.HOME_WIN, MatchResult.WIN):
        return "home"
    if result in (MatchResult.AWAY_WIN, MatchResult.LOSS):
        return "away"
    return "draw"


def _result_from_scores(home_score: int, away_score: int) -> MatchResult:
    if home_score > away_score:
        return MatchResult.HOME_WIN
    if home_score < away_score:
        return MatchResult.AWAY_WIN
    return MatchResult.DRAW


def _goals(candidates: List) -> int:
    return sum(c.goals for c in candidates)


def follow_edited_goals(
    scores_val: str,
    res_val: str,
    old_score_text: str,
    old_result_text: str,
    old_goals: Tuple[int, int],
    new_goals: Tuple[int, int],
) -> Tuple[str, str]:
    """Lets the prefilled score and result move with the player goals when the user didn't touch them.

    Returns the score and result text to parse. A score or result the user typed is kept, and so is a
    score that never matched the goals (entered by hand) or a winner of a level match (penalties).
    """
    if scores_val and scores_val == old_score_text and old_score_text == f"{old_goals[0]}, {old_goals[1]}":
        scores_val = f"{new_goals[0]}, {new_goals[1]}"

    shown = scores_val or f"{new_goals[0]}, {new_goals[1]}"  # a cleared score means the goal totals
    if res_val and res_val == old_result_text and shown != old_score_text:
        try:
            old_h, old_a = [int(x) for x in old_score_text.split(",")]
            new_h, new_a = [int(x) for x in shown.split(",")]
        except ValueError:
            return scores_val, res_val
        followed_score = _side(MatchResult.from_str(old_result_text)) == _side(_result_from_scores(old_h, old_a))
        if followed_score and new_h != new_a:
            res_val = _result_from_scores(new_h, new_a).value
    return scores_val, res_val


class AutoMatch(NamedTuple):
    """A typed match whose score, result and team names come from the player lines."""

    home: List[OCRPlayerCandidate]
    away: List[OCRPlayerCandidate]
    home_team: str
    away_team: str
    home_score: int
    away_score: int
    result: MatchResult

    @property
    def notes(self) -> str:
        return f"Score: {self.home_team} {self.home_score} - {self.away_score} {self.away_team} ({self.result.value})"


def auto_match_from_player_lines(home_text: str, away_text: str, retry_hint: str) -> AutoMatch:
    """Parses 'Name, Goals, Assists' lines for both teams and works out the rest.

    Each team's score is its players' goal total, the result follows the score,
    and each team is named after its players joined with ' & '.
    Raises ValueError with a message for the user when the lines are not valid.
    """
    home, home_errs = parse_modal_candidate_lines(home_text, prefix="Home")
    away, away_errs = parse_modal_candidate_lines(away_text, prefix="Away")
    errors = home_errs + away_errs
    if errors:
        raise ValueError("❌ **Validation Errors in Stats:**\n" + "\n".join(errors[:5]) + f"\n\n{retry_hint}")

    if len(home) < 2 or len(away) < 2:
        raise ValueError(
            f"❌ Co-op matches require at least 2 players in both Home and Away teams (got {len(home)} Home vs {len(away)} Away).\n\n{retry_hint}"
        )

    if len(home) != len(away):
        raise ValueError(
            f"❌ Home and Away teams must have an equal number of players (got {len(home)} Home vs {len(away)} Away). It cannot be unequal.\n\n{retry_hint}"
        )

    duplicate = duplicate_player_error(home + away)
    if duplicate:
        raise ValueError(f"❌ {duplicate}\n\n{retry_hint}")

    home_score = sum(c.goals for c in home)
    away_score = sum(c.goals for c in away)
    if home_score > away_score:
        result = MatchResult.HOME_WIN
    elif home_score < away_score:
        result = MatchResult.AWAY_WIN
    else:
        result = MatchResult.DRAW

    return AutoMatch(
        home=home,
        away=away,
        home_team=" & ".join(c.player for c in home),
        away_team=" & ".join(c.player for c in away),
        home_score=home_score,
        away_score=away_score,
        result=result,
    )


class EditStatsModal(discord.ui.Modal, title="Edit Match Players, Stats & Result"):
    """Modal allowing manual correction of player names, goals, assists, scores, and result."""

    home_stats_input = discord.ui.TextInput(
        label="Home Players: Name, Goals, Assists",
        style=discord.TextStyle.paragraph,
        placeholder="Skan, 3, 1\nSuri, 1, 2",
        required=True,
        max_length=1000,
    )

    away_stats_input = discord.ui.TextInput(
        label="Away Players: Name, Goals, Assists",
        style=discord.TextStyle.paragraph,
        placeholder="Alex, 1, 0\nBob, 0, 1",
        required=False,
        max_length=1000,
    )

    scores_input = discord.ui.TextInput(
        label="Home Score, Away Score (e.g. 4, 2)",
        style=discord.TextStyle.short,
        placeholder="4, 2",
        required=False,
        max_length=50,
    )

    teams_input = discord.ui.TextInput(
        label="Home Team, Away Team (optional)",
        style=discord.TextStyle.short,
        placeholder="Home, Away",
        required=False,
        max_length=200,
    )

    result_input = discord.ui.TextInput(
        label="Result: Home Win, Away Win, or Draw",
        style=discord.TextStyle.short,
        placeholder="Home Win",
        required=False,
        max_length=20,
    )

    def __init__(self, parent_view: MatchPreviewView) -> None:
        super().__init__()
        self.parent_view = parent_view
        self.stats_input = self.home_stats_input

        h_lines = [f"{c.player}, {c.goals}, {c.assists}" for c in parent_view.candidates]
        self.home_stats_input.default = "\n".join(h_lines) if h_lines else ""

        a_lines = [f"{a.player}, {a.goals}, {a.assists}" for a in (parent_view.away_candidates or [])]
        self.away_stats_input.default = "\n".join(a_lines) if a_lines else ""

        self.result_input.default = parent_view.result.value

        h_score = getattr(parent_view, "home_score", None)
        a_score = getattr(parent_view, "away_score", None)
        if h_score is not None and a_score is not None:
            self.scores_input.default = f"{h_score}, {a_score}"

        h_team = getattr(parent_view, "home_team", "Home")
        a_team = getattr(parent_view, "away_team", "Away")
        self.teams_input.default = f"{h_team}, {a_team}"

        # What the form showed, so on submit we can tell which fields the user changed
        away = parent_view.away_candidates or []
        self._old_goals = (_goals(parent_view.candidates), _goals(away))
        self._old_names = (
            " & ".join(c.player for c in parent_view.candidates),
            " & ".join(a.player for a in away),
        )
        self._old_teams = (h_team, a_team)

    def _parse_candidate_lines(
        self, text: str, prefix: str = ""
    ) -> Tuple[List[OCRPlayerCandidate], List[str]]:
        return parse_modal_candidate_lines(text, prefix=prefix)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        # The form may have been opened before Confirm & Save was clicked
        if getattr(self.parent_view, "_saving", False):
            await interaction.response.send_message(
                "⏳ This match is already being saved, so the edit wasn't applied.", ephemeral=True
            )
            return

        new_home_c, home_errs = self._parse_candidate_lines(self.home_stats_input.value, prefix="Home")
        new_away_c, away_errs = self._parse_candidate_lines(self.away_stats_input.value, prefix="Away")
        all_errors = home_errs + away_errs

        if all_errors:
            error_msg = "\n".join(all_errors[:5])
            await interaction.response.send_message(
                f"❌ **Validation Errors in Edited Stats:**\n{error_msg}\n\nPlease click **Edit Stats** and try again.",
                ephemeral=True,
            )
            return

        if len(new_home_c) < 2 or len(new_away_c) < 2:
            await interaction.response.send_message(
                f"❌ Co-op matches require at least 2 players in both Home and Away teams (got {len(new_home_c)} Home vs {len(new_away_c)} Away).\n\nPlease click **Edit Stats** and try again.",
                ephemeral=True,
            )
            return

        if len(new_home_c) != len(new_away_c):
            await interaction.response.send_message(
                f"❌ Home and Away teams must have an equal number of players (got {len(new_home_c)} Home vs {len(new_away_c)} Away). It cannot be unequal.\n\nPlease click **Edit Stats** and try again.",
                ephemeral=True,
            )
            return

        duplicate = duplicate_player_error(new_home_c + new_away_c)
        if duplicate:
            await interaction.response.send_message(
                f"❌ {duplicate}\n\nPlease click **Edit Stats** and try again.", ephemeral=True
            )
            return

        # Check everything before changing the preview, so a rejected edit changes nothing
        scores_val, res_val = follow_edited_goals(
            self.scores_input.value.strip(),
            self.result_input.value.strip(),
            self.scores_input.default or "",
            self.result_input.default or "",
            self._old_goals,
            (_goals(new_home_c), _goals(new_away_c)),
        )
        try:
            home_score, away_score, result = _parse_scores_and_result(scores_val, res_val, new_home_c, new_away_c)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        # Team names: what the user typed, or the new player names if the old ones were left as they were
        teams_val = self.teams_input.value.strip()
        h_t, a_t = ([t.strip() for t in teams_val.split(",", 1)] if "," in teams_val else ("", ""))
        new_names = (" & ".join(c.player for c in new_home_c), " & ".join(a.player for a in new_away_c))
        for idx, typed in enumerate((h_t, a_t)):
            old = self._old_teams[idx]
            # Left as it was, and it was just the old players (or an empty side's placeholder)
            was_automatic = old == self._old_names[idx] or (not self._old_names[idx] and old in ("Home", "Away"))
            if typed == old and was_automatic:
                typed = new_names[idx]
            if typed:
                setattr(self.parent_view, ("home_team", "away_team")[idx], typed)

        self.parent_view.home_score = home_score
        self.parent_view.away_score = away_score
        self.parent_view.result = result
        self.parent_view.candidates = new_home_c
        self.parent_view.away_candidates = new_away_c
        self.parent_view.error_note = None

        new_embed = build_preview_embed(
            candidates=self.parent_view.candidates,
            result=self.parent_view.result,
            home_team=self.parent_view.home_team,
            away_team=self.parent_view.away_team,
            home_score=self.parent_view.home_score,
            away_score=self.parent_view.away_score,
            away_candidates=self.parent_view.away_candidates,
        )
        await interaction.response.edit_message(embed=new_embed, view=self.parent_view)


class EditTypedMatchModal(discord.ui.Modal, title="Edit Match: Players, Stats & Result"):
    """Edit form for typed matches: player lines and optional result override (e.g. penalties)."""

    # Longer than the add form allows: the prefilled lines can grow (", " spacing, full player names)
    home_stats_input = discord.ui.TextInput(
        label="Home Players: Name, Goals, Assists",
        style=discord.TextStyle.paragraph,
        placeholder="Skan, 2, 0\nLilly, 0, 1",
        required=True,
        max_length=1000,
    )

    away_stats_input = discord.ui.TextInput(
        label="Away Players: Name, Goals, Assists",
        style=discord.TextStyle.paragraph,
        placeholder="Suri, 1, 2\nAnnie, 2, 1",
        required=False,
        max_length=1000,
    )

    result_input = discord.ui.TextInput(
        label="Result Override (optional, e.g. penalties)",
        style=discord.TextStyle.short,
        placeholder="Home Win, Away Win, or Draw (blank = auto)",
        required=False,
        max_length=20,
    )

    def __init__(self, parent_view: MatchPreviewView) -> None:
        super().__init__()
        self.parent_view = parent_view
        self.home_stats_input.default = "\n".join(
            f"{c.player}, {c.goals}, {c.assists}" for c in parent_view.candidates
        )
        self.away_stats_input.default = "\n".join(
            f"{a.player}, {a.goals}, {a.assists}" for a in parent_view.away_candidates
        )
        self.result_input.default = ""

    async def on_submit(self, interaction: discord.Interaction) -> None:
        view = self.parent_view
        # The form may have been opened before Confirm & Save was clicked
        if view._saving:
            await interaction.response.send_message(
                "⏳ This match is already being saved, so the edit wasn't applied.", ephemeral=True
            )
            return

        try:
            match = auto_match_from_player_lines(
                self.home_stats_input.value,
                self.away_stats_input.value,
                "Please click **Edit Stats** and try again.",
            )
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        final_result = match.result
        res_val = self.result_input.value.strip()
        if res_val:
            try:
                final_result = MatchResult.from_str(res_val)
            except ValueError:
                await interaction.response.send_message(
                    f"❌ Invalid result '{res_val}'. Must be Home Win, Away Win, or Draw.",
                    ephemeral=True,
                )
                return

        view.candidates = match.home
        view.away_candidates = match.away
        view.home_team = match.home_team
        view.away_team = match.away_team
        view.home_score = match.home_score
        view.away_score = match.away_score
        view.result = final_result
        view.notes = f"Score: {match.home_team} {match.home_score} - {match.away_score} {match.away_team} ({final_result.value})"
        view.error_note = None

        new_embed = build_preview_embed(
            candidates=match.home,
            result=final_result,
            home_team=match.home_team,
            away_team=match.away_team,
            home_score=match.home_score,
            away_score=match.away_score,
            away_candidates=match.away,
        )
        await interaction.response.edit_message(embed=new_embed, view=view)


def build_matches_page_embed(
    all_matches_desc: List[MatchRecord],
    page_index: int = 0,
    page_size: int = 5,
) -> discord.Embed:
    """Builds a paginated embed listing saved matches (newest first)."""
    total_matches = len(all_matches_desc)
    total_pages = max(1, (total_matches + page_size - 1) // page_size)
    bounded_page = max(0, min(page_index, total_pages - 1))
    start_idx = bounded_page * page_size
    end_idx = min(start_idx + page_size, total_matches)
    page_items = all_matches_desc[start_idx:end_idx]

    embed = discord.Embed(
        title=f"📜 Match History (Page {bounded_page + 1} of {total_pages})",
        color=discord.Color.purple(),
        timestamp=datetime.now(),
    )

    lines = [
        f"**{idx}.** {format_match_scoreline(m)}\n   🆔 `{m.match_id}`"
        for idx, m in enumerate(page_items, start=start_idx + 1)
    ]
    embed.description = "\n\n".join(lines) if lines else "*No matches recorded.*"
    embed.set_footer(
        text=f"Showing {start_idx + 1}–{end_idx} of {total_matches} total matches • Use buttons to browse pages"
    )
    return embed


class MatchesPaginationView(discord.ui.View):
    """Interactive pagination controls for /matches (5 matches per page by default)."""

    def __init__(
        self,
        matches_desc: List[MatchRecord],
        author_id: int,
        page_size: int = 5,
        timeout: float = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.matches_desc = matches_desc
        self.author_id = author_id
        self.page_size = page_size
        self.current_page = 0
        self.total_pages = max(1, (len(self.matches_desc) + page_size - 1) // page_size)
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.prev_button.disabled = (self.current_page == 0)
        self.next_button.disabled = (self.current_page >= self.total_pages - 1)
        self.page_indicator.label = f"Page {self.current_page + 1}/{self.total_pages}"

    def build_current_page_embed(self) -> discord.Embed:
        return build_matches_page_embed(
            self.matches_desc,
            page_index=self.current_page,
            page_size=self.page_size,
        )

    @discord.ui.button(label="◀ Prev", style=discord.ButtonStyle.secondary, custom_id="matches_prev")
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("❌ Only the command invoker can change pages.", ephemeral=True)
            return
        if self.current_page > 0:
            self.current_page -= 1
            self._update_buttons()
            await interaction.response.edit_message(embed=self.build_current_page_embed(), view=self)

    @discord.ui.button(label="Page 1/1", style=discord.ButtonStyle.primary, disabled=True, custom_id="matches_page")
    async def page_indicator(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        pass

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary, custom_id="matches_next")
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("❌ Only the command invoker can change pages.", ephemeral=True)
            return
        if self.current_page < self.total_pages - 1:
            self.current_page += 1
            self._update_buttons()
            await interaction.response.edit_message(embed=self.build_current_page_embed(), view=self)


def build_paginated_embeds_from_lines(
    lines: List[str],
    title: str,
    color: discord.Color,
    page_size: int = 5,
    header_desc: str = "",
    footer_prefix: str = "",
    separator: str = "\n\n",
) -> List[discord.Embed]:
    """Splits formatted lines into evenly sized Discord embeds for EmbedPaginationView."""
    total_items = len(lines)
    total_pages = max(1, (total_items + page_size - 1) // page_size)
    pages: List[discord.Embed] = []
    for p_idx in range(total_pages):
        start = p_idx * page_size
        end = min(start + page_size, total_items)
        chunk = lines[start:end]
        body = separator.join(chunk)
        desc = f"{header_desc}\n\n{body}" if header_desc else body
        embed = discord.Embed(
            title=f"{title}" + (f" (Page {p_idx + 1}/{total_pages})" if total_pages > 1 else ""),
            description=desc,
            color=color,
            timestamp=datetime.now(),
        )
        footer_parts = []
        if total_pages > 1:
            footer_parts.append(f"Page {p_idx + 1} of {total_pages} ({start + 1}–{end} of {total_items})")
        if footer_prefix:
            footer_parts.append(footer_prefix)
        if footer_parts:
            embed.set_footer(text=" • ".join(footer_parts))
        pages.append(embed)
    return pages


class EmbedPaginationView(discord.ui.View):
    """Reusable Prev/Next pagination view for any list or leaderboard embed."""

    def __init__(
        self,
        pages: List[discord.Embed],
        author_id: int,
        custom_prefix: str = "page",
        timeout: float = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.pages = pages or [discord.Embed(description="No items.")]
        self.author_id = author_id
        self.current_page = 0
        self.total_pages = len(self.pages)
        self.prev_button.custom_id = f"{custom_prefix}_prev"
        self.page_indicator.custom_id = f"{custom_prefix}_ind"
        self.next_button.custom_id = f"{custom_prefix}_next"
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.prev_button.disabled = (self.current_page == 0)
        self.next_button.disabled = (self.current_page >= self.total_pages - 1)
        self.page_indicator.label = f"Page {self.current_page + 1}/{self.total_pages}"

    def build_current_page_embed(self) -> discord.Embed:
        return self.pages[self.current_page]

    @discord.ui.button(label="◀ Prev", style=discord.ButtonStyle.secondary)
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("❌ Only the command invoker can change pages.", ephemeral=True)
            return
        if self.current_page > 0:
            self.current_page -= 1
            self._update_buttons()
            await interaction.response.edit_message(embed=self.build_current_page_embed(), view=self)

    @discord.ui.button(label="Page 1/1", style=discord.ButtonStyle.primary, disabled=True)
    async def page_indicator(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        pass

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("❌ Only the command invoker can change pages.", ephemeral=True)
            return
        if self.current_page < self.total_pages - 1:
            self.current_page += 1
            self._update_buttons()
            await interaction.response.edit_message(embed=self.build_current_page_embed(), view=self)


class MOTMVoteView(discord.ui.View):
    """Interactive 1-click Community MOTM poll attached to match announcements."""

    def __init__(
        self,
        match_id: str,
        players: List[str],
        base_embed: discord.Embed,
        timeout: float = 600.0,
        data_dir: Optional[Path] = None,
    ) -> None:
        super().__init__(timeout=timeout)
        self.match_id = match_id
        self.data_dir = data_dir
        # Preserve order, unique player names (up to 10 buttons max)
        seen: set[str] = set()
        self.players: List[str] = []
        for p in players:
            if p not in seen:
                seen.add(p)
                self.players.append(p)
            if len(self.players) >= 10:
                break

        self.base_embed = base_embed
        self.votes: Dict[int, str] = {}
        self.message: Optional[discord.Message] = None

        for idx, player_name in enumerate(self.players):
            btn = discord.ui.Button(
                label=player_name,
                style=discord.ButtonStyle.secondary,
                custom_id=f"motm_vote_{match_id}_{idx}",
                row=idx // 5,
            )
            btn.callback = self._make_callback(player_name)
            self.add_item(btn)

        # Excuse button comes last so player buttons keep lining up with self.players
        if data_dir is not None:
            excuse_btn = discord.ui.Button(
                label="File an excuse",
                emoji="🗯️",
                style=discord.ButtonStyle.danger,
                custom_id=f"motm_excuse_{match_id}",
                row=2,
            )
            excuse_btn.callback = self._open_excuse_modal
            self.add_item(excuse_btn)

    async def _open_excuse_modal(self, interaction: discord.Interaction) -> None:
        from engagement_commands import ExcuseModal

        await interaction.response.send_modal(ExcuseModal(match_id=self.match_id, data_dir=self.data_dir))

    def _tally_counts(self) -> Dict[str, int]:
        counts: Dict[str, int] = {p: 0 for p in self.players}
        for chosen in self.votes.values():
            if chosen in counts:
                counts[chosen] += 1
        return counts

    def _refresh_poll_ui(self, closed: bool = False) -> None:
        counts = self._tally_counts()
        for item, player_name in zip(self.children, self.players):
            if isinstance(item, discord.ui.Button):
                cnt = counts.get(player_name, 0)
                item.label = f"{player_name} ({cnt})" if cnt > 0 else player_name
        if closed:
            for item in self.children:
                item.disabled = True

        total_votes = sum(counts.values())
        if total_votes == 0:
            poll_text = "No votes cast." if closed else "Click a player below to vote! (Open for 10 mins)"
        else:
            top_votes = max(counts.values())
            leaders = [p for p, c in counts.items() if c == top_votes]
            leader_str = " & ".join(leaders)
            if closed:
                poll_text = f"🏆 **Final Community MOTM:** **{leader_str}** ({top_votes} vote{'s' if top_votes != 1 else ''}) • Total Votes: {total_votes}"
            else:
                poll_text = f"👑 **Leading:** **{leader_str}** ({top_votes} vote{'s' if top_votes != 1 else ''}) • Total Votes: {total_votes}"

        # Update existing poll field or append if missing
        for idx, f in enumerate(self.base_embed.fields):
            if f.name == "🗳️ Community MOTM Poll":
                self.base_embed.set_field_at(idx, name="🗳️ Community MOTM Poll", value=poll_text, inline=False)
                return
        self.base_embed.add_field(name="🗳️ Community MOTM Poll", value=poll_text, inline=False)

    def _make_callback(self, player_name: str):
        async def _callback(interaction: discord.Interaction) -> None:
            self.votes[interaction.user.id] = player_name
            self._refresh_poll_ui(closed=False)
            await interaction.response.edit_message(embed=self.base_embed, view=self)
            await interaction.followup.send(
                f"✅ You voted for **{player_name}** as Community MOTM!",
                ephemeral=True,
            )

        return _callback

    async def on_timeout(self) -> None:
        self._refresh_poll_ui(closed=True)
        if self.message is not None:
            try:
                await self.message.edit(embed=self.base_embed, view=self)
            except Exception as exc:
                LOGGER.debug("Could not close MOTM poll message: %s", exc)


class MatchPreviewView(discord.ui.View):
    """Interactive preview controls for verifying and persisting extracted stats."""

    def __init__(
        self,
        submitting_user_id: int,
        candidates: List[OCRPlayerCandidate],
        result: MatchResult,
        excel_manager: ExcelManager,
        image_hash: str,
        home_team: str = "Home",
        away_team: str = "Away",
        home_score: Optional[int] = None,
        away_score: Optional[int] = None,
        away_candidates: Optional[List[OCRPlayerCandidate]] = None,
        notes: str = "",
        error_note: Optional[str] = None,
        config: Optional[BotConfig] = None,
        timeout: float = 300.0,
        auto_calculate: bool = False,
    ) -> None:
        super().__init__(timeout=timeout)
        # True for typed matches: score, result and team names always come from the player lines
        self.auto_calculate = auto_calculate
        self.submitting_user_id = submitting_user_id
        self.candidates = candidates
        self.result = result
        self.excel_manager = excel_manager
        self.image_hash = image_hash
        self.home_team = home_team
        self.away_team = away_team
        self.home_score = home_score
        self.away_score = away_score
        self.away_candidates = away_candidates or []
        self.notes = notes
        self.error_note = error_note
        self.config = config
        self._saving = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.submitting_user_id:
            await interaction.response.send_message(
                "❌ You cannot interact with another player's match preview.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Confirm & Save", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        num_home = len(self.candidates)
        num_away = len(self.away_candidates)

        if num_home < 2 or num_away < 2:
            await interaction.response.send_message(
                f"❌ Co-op matches require at least 2 players in both Home and Away teams (got {num_home} Home vs {num_away} Away). Please use **Edit Stats** to update the roster.",
                ephemeral=True,
            )
            return

        if num_home != num_away:
            await interaction.response.send_message(
                f"❌ Home and Away teams must have an equal number of players (got {num_home} Home vs {num_away} Away). It cannot be unequal. Please use **Edit Stats** to balance the teams.",
                ephemeral=True,
            )
            return

        duplicate = duplicate_player_error(self.candidates + self.away_candidates)
        if duplicate:
            await interaction.response.send_message(f"❌ {duplicate} Please use **Edit Stats**.", ephemeral=True)
            return

        # Claim the save before the first await so a second click cannot record it twice
        if self._saving:
            await interaction.response.send_message("⏳ This match is already being saved.", ephemeral=True)
            return
        self._saving = True
        saved = False

        await interaction.response.defer(ephemeral=True)

        match_id = self.excel_manager.generate_match_id()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # Determine individual player result for Home and Away players:
        # Home Win -> Home players get WIN, Away players get LOSS
        # Away Win -> Home players get LOSS, Away players get WIN
        # Draw -> Both get DRAW
        if self.result in (MatchResult.HOME_WIN, MatchResult.WIN):
            h_outcome = MatchResult.WIN
            a_outcome = MatchResult.LOSS
        elif self.result in (MatchResult.AWAY_WIN, MatchResult.LOSS):
            h_outcome = MatchResult.LOSS
            a_outcome = MatchResult.WIN
        else:
            h_outcome = MatchResult.DRAW
            a_outcome = MatchResult.DRAW

        player_stats: List[PlayerStat] = []
        for c in self.candidates:
            player_stats.append(
                PlayerStat(
                    player=c.player,
                    goals=c.goals,
                    assists=c.assists,
                    result=h_outcome,
                )
            )

        for a in self.away_candidates:
            player_stats.append(
                PlayerStat(
                    player=a.player,
                    goals=a.goals,
                    assists=a.assists,
                    result=a_outcome,
                )
            )

        h_val = self.home_score if self.home_score is not None else sum(c.goals for c in self.candidates)
        a_val = self.away_score if self.away_score is not None else sum(a.goals for a in self.away_candidates)
        # Always rebuilt from the current values: Edit Stats can change scores, teams and result after the preview was made
        final_notes = f"Score: {self.home_team} {h_val} - {a_val} {self.away_team} ({self.result.value})"

        record = MatchRecord(
            match_id=match_id,
            date=now_str,
            result=self.result,
            submitted_by=interaction.user.display_name,
            screenshot_ref=f"sha256:{self.image_hash[:16]}" if self.image_hash else "",
            notes=final_notes,
            player_stats=player_stats,
        )

        try:
            matches_before = await self.excel_manager.get_all_matches()
            await self.excel_manager.save_match(record)
            saved = True
            if self.image_hash:
                RECENT_IMAGE_HASHES.add(self.image_hash)

            # Recalculate aggregates and update Leaderboard sheet in workbook
            all_stats = await self.excel_manager.get_all_player_stats()
            all_matches = await self.excel_manager.get_all_matches()
            aggregates = calculate_player_aggregates(all_stats, matches=all_matches)
            await self.excel_manager.update_leaderboard_sheet(list(aggregates.values()))

            highlights = calculate_match_motm_and_milestones(record, all_matches)

            kickoff_result: Optional[dict] = None
            try:
                kickoff_result = engagement.resolve_kickoff(
                    self.excel_manager.workbook_path.parent, PREDICTIONS_MANAGER, record, h_val, a_val
                )
            except Exception as k_exc:
                LOGGER.warning("Could not score kickoff predictions: %s", k_exc)

            # Disable buttons
            for child in self.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True

            score_line = f" ({self.home_team} **{h_val} - {a_val}** {self.away_team})"
            success_embed = discord.Embed(
                title=f"✅ Match Saved — ID: {match_id}",
                description=f"Match recorded for **{len(player_stats)}** player(s) as a **{self.result.value}**{score_line}.",
                color=discord.Color.green(),
                timestamp=datetime.now(),
            )
            for ps in player_stats:
                is_win = ps.result in (MatchResult.WIN, MatchResult.HOME_WIN)
                res_tag = "🏆 Win" if is_win else ("❌ Loss" if ps.result in (MatchResult.LOSS, MatchResult.AWAY_WIN) else "🤝 Draw")
                success_embed.add_field(
                    name=f"⚽ {ps.player} ({res_tag})",
                    value=f"Goals: **{ps.goals}** | Assists: **{ps.assists}**",
                    inline=True,
                )

            motm = highlights.get("motm")
            milestones = highlights.get("milestones", [])
            if motm:
                success_embed.add_field(
                    name="⭐ Man of the Match",
                    value=f"**{motm['player']}** ({motm['goals']}G, {motm['assists']}A • Rating Score: {motm['score']})",
                    inline=False,
                )
            if milestones:
                success_embed.add_field(
                    name="🏆 Milestones & Highlights",
                    value="\n".join(milestones),
                    inline=False,
                )

            success_embed.set_footer(text="Saved to data/matches.xlsx. Use /leaderboard or /record to view updated stats.")

            await interaction.edit_original_response(embed=success_embed, view=self)

            # Announce MOTM, Milestones & AI Pundit review publicly ONLY in channel 1525228800999428268
            match_announce_channel_id = 1525228800999428268
            target_channel = None
            if interaction.guild:
                target_channel = interaction.guild.get_channel(match_announce_channel_id)
            if target_channel is None and getattr(interaction, "client", None):
                target_channel = interaction.client.get_channel(match_announce_channel_id)
                if target_channel is None:
                    try:
                        target_channel = await interaction.client.fetch_channel(match_announce_channel_id)
                    except Exception:
                        target_channel = None

            if isinstance(target_channel, discord.abc.Messageable):
                try:
                    announce_embed = discord.Embed(
                        title=f"📣 Match Saved — {format_match_scoreline(record)}",
                        color=discord.Color.gold(),
                        timestamp=datetime.now(),
                    )
                    if motm:
                        announce_embed.add_field(
                            name="⭐ Man of the Match",
                            value=f"👑 **{motm['player']}** — **{motm['goals']}G, {motm['assists']}A**",
                            inline=False,
                        )
                    if milestones:
                        announce_embed.add_field(
                            name="🏆 Milestones Unlocked",
                            value="\n".join(milestones),
                            inline=False,
                        )

                    match_badges = calculate_match_badges(record, home_score=h_val, away_score=a_val)
                    if match_badges:
                        announce_embed.add_field(
                            name="🏷️ Match Badges",
                            value="\n".join(match_badges),
                            inline=False,
                        )

                    stat_facts = calculate_match_stat_facts(record, all_matches, max_facts=1)
                    if stat_facts:
                        announce_embed.add_field(
                            name="💡 Stat Fact",
                            value=stat_facts[0],
                            inline=False,
                        )

                    if kickoff_result:
                        pred_winners = kickoff_result["winners"]
                        w_lines = [
                            f"• **{w['user_name']}**: +{w['points']} pts" + (" *(Exact Score! 🎯)*" if w.get("exact_score") else "")
                            for w in pred_winners
                        ] or ["Nobody called it!"]
                        announce_embed.add_field(
                            name=f"🎯 Matchday Predictions ({kickoff_result['outcome']} {kickoff_result['score']})",
                            value="\n".join(w_lines),
                            inline=False,
                        )

                    banner_file: Optional[discord.File] = None
                    try:
                        banner_buf = render_match_summary_card(
                            record,
                            self.home_team,
                            self.away_team,
                            h_val,
                            a_val,
                            self.result,
                        )
                        banner_filename = f"match_summary_{record.match_id}.png"
                        banner_file = discord.File(fp=banner_buf, filename=banner_filename)
                        announce_embed.set_image(url=f"attachment://{banner_filename}")
                    except Exception as card_exc:
                        LOGGER.warning("Could not render match summary card: %s", card_exc)

                    motm_view: Optional[MOTMVoteView] = None
                    if record.player_stats:
                        announce_embed.add_field(
                            name="🗳️ Community MOTM Poll",
                            value="Click a player below to vote! (Open for 10 mins)",
                            inline=False,
                        )
                        motm_view = MOTMVoteView(
                            match_id=record.match_id,
                            players=[p.player for p in record.player_stats],
                            base_embed=announce_embed,
                            data_dir=self.excel_manager.workbook_path.parent,
                        )

                    send_kwargs: Dict[str, object] = {"embed": announce_embed}
                    if banner_file:
                        send_kwargs["file"] = banner_file
                    if motm_view:
                        send_kwargs["view"] = motm_view

                    sent_msg = await target_channel.send(**send_kwargs)
                    if motm_view:
                        motm_view.message = sent_msg
                except Exception as pub_exc:
                    LOGGER.warning("Public match announcement failed: %s", pub_exc)

                # Automatic AI Pundit Desk Review (Performance-based Drury, Keane, and Locker Room strictly for this match)
                try:
                    from ai_pundit import build_pundit_embed, generate_pundit_review

                    pundit_scoreline = format_match_scoreline(record)
                    api_key = self.config.groq_api_key if self.config else None
                    model = self.config.groq_vision_model if self.config else "qwen/qwen3.8-27b"
                    p_review = await generate_pundit_review(
                        record,
                        scoreline=pundit_scoreline,
                        api_key=api_key,
                        model=model,
                    )
                    p_embed = build_pundit_embed(p_review, record)
                    await target_channel.send(embed=p_embed)
                except Exception as p_exc:
                    LOGGER.warning("Automatic pundit breakdown failed: %s", p_exc)

                # Automatic Hall of Fame trigger if any record was overwritten
                try:
                    hof_updates = detect_hall_of_fame_overwrites(matches_before, all_matches)
                    if hof_updates:
                        hof_after = calculate_hall_of_fame(all_matches)
                        hof_embed = build_hall_of_fame_embed(hof_after, new_entries=hof_updates)
                        await target_channel.send(
                            content="🏛️ 🏆 **HALL OF FAME OVERWRITTEN — A NEW ENTRY HAS ARRIVED!** 🏆 🏛️",
                            embed=hof_embed,
                        )
                except Exception as hof_exc:
                    LOGGER.warning("Automatic Hall of Fame check failed: %s", hof_exc)

            LOGGER.info("Match %s saved by user %s (%s)", match_id, interaction.user.name, interaction.user.id)
        except PermissionError:
            if saved:
                LOGGER.warning("Workbook locked after match %s was saved", match_id)
                await interaction.followup.send(
                    f"⚠️ Match **{match_id}** was saved, but a follow-up step failed because the workbook is locked. Don't submit it again.",
                    ephemeral=True,
                )
                return
            self._saving = False
            LOGGER.warning("Excel workbook locked during match save: %s", match_id)
            await interaction.followup.send(
                "⚠️ **Excel File Locked:** `data/matches.xlsx` is currently open in Microsoft Excel or another application. Please close the file and click **Confirm & Save** again.",
                ephemeral=True,
            )
        except Exception as exc:
            if saved:
                LOGGER.error("Match %s saved, but a follow-up step failed: %s", match_id, exc)
                await interaction.followup.send(
                    f"⚠️ Match **{match_id}** was saved, but a follow-up step failed: {exc}. Don't submit it again.",
                    ephemeral=True,
                )
                return
            self._saving = False
            LOGGER.error("Failed to persist match %s: %s", match_id, exc)
            await interaction.followup.send(
                f"❌ An error occurred while saving the match to Excel: {exc}",
                ephemeral=True,
            )

    @discord.ui.button(label="Edit Stats", style=discord.ButtonStyle.primary, emoji="✏️")
    async def edit_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self._saving:
            await interaction.response.send_message("⏳ This match is already being saved.", ephemeral=True)
            return
        modal = EditTypedMatchModal(parent_view=self) if self.auto_calculate else EditStatsModal(parent_view=self)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger, emoji="❌")
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self._saving:
            await interaction.response.send_message("⏳ This match is already being saved.", ephemeral=True)
            return
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

        cancel_embed = discord.Embed(
            title="🚫 Match Submission Cancelled",
            description="The match preview was discarded. No data was saved.",
            color=discord.Color.light_grey(),
        )
        await interaction.response.edit_message(embed=cancel_embed, view=self)

    async def on_timeout(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True


class AddMatchTextModal(discord.ui.Modal, title="Add Match: Name, Goals, Assists"):
    """Typed match entry: only the player lines; score, result and team names are worked out from them."""

    home_stats_input = discord.ui.TextInput(
        label="Home Players: Name, Goals, Assists",
        style=discord.TextStyle.paragraph,
        placeholder="Skan, 2, 0\nLilly, 0, 1",
        required=True,
        max_length=500,
    )

    away_stats_input = discord.ui.TextInput(
        label="Away Players: Name, Goals, Assists",
        style=discord.TextStyle.paragraph,
        placeholder="Suri, 1, 2\nAnnie, 2, 1",
        required=False,
        max_length=500,
    )

    def __init__(self, excel_manager: ExcelManager, config: Optional[BotConfig] = None) -> None:
        super().__init__()
        self.excel_manager = excel_manager
        self.config = config

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            match = auto_match_from_player_lines(
                self.home_stats_input.value,
                self.away_stats_input.value,
                "Please run `/add-match-text` and try again.",
            )
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        preview_embed = build_preview_embed(
            candidates=match.home,
            result=match.result,
            home_team=match.home_team,
            away_team=match.away_team,
            home_score=match.home_score,
            away_score=match.away_score,
            away_candidates=match.away,
        )

        view = MatchPreviewView(
            submitting_user_id=interaction.user.id,
            candidates=match.home,
            result=match.result,
            excel_manager=self.excel_manager,
            image_hash="",
            home_team=match.home_team,
            away_team=match.away_team,
            home_score=match.home_score,
            away_score=match.away_score,
            away_candidates=match.away,
            notes=match.notes,
            config=self.config,
            auto_calculate=True,
        )

        await interaction.response.send_message(embed=preview_embed, view=view, ephemeral=True)


def _parse_scores_and_result(
    scores_val: str,
    res_val: str,
    home_c: List[OCRPlayerCandidate],
    away_c: List[OCRPlayerCandidate],
) -> Tuple[int, int, MatchResult]:
    """Parses 'home, away' score text and match result; a blank score means the goal totals."""
    if scores_val:
        score = re.fullmatch(r"(\d+)\s*,\s*(\d+)", scores_val)
        if not score:
            raise ValueError(f"Invalid score '{scores_val}'. Type it as home, away (for example 3, 2).")
        h_score, a_score = int(score.group(1)), int(score.group(2))
    else:
        h_score = sum(c.goals for c in home_c)
        a_score = sum(a.goals for a in away_c)

    if res_val:
        res = MatchResult.from_str(res_val)
    elif h_score > a_score:
        res = MatchResult.HOME_WIN
    elif h_score < a_score:
        res = MatchResult.AWAY_WIN
    else:
        res = MatchResult.DRAW

    return h_score, a_score, res


class EditSavedMatchModal(discord.ui.Modal, title="Edit Saved Match"):
    """Modal pre-populated with a saved match's stats to fix typos without deleting."""

    home_stats_input = discord.ui.TextInput(
        label="Home Players: Name, Goals, Assists",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=1000,
    )

    away_stats_input = discord.ui.TextInput(
        label="Away Players: Name, Goals, Assists",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=1000,
    )

    scores_input = discord.ui.TextInput(
        label="Home Score, Away Score (e.g. 3, 2)",
        style=discord.TextStyle.short,
        required=False,
        max_length=50,
    )

    result_input = discord.ui.TextInput(
        label="Result: Home Win, Away Win, or Draw",
        style=discord.TextStyle.short,
        required=False,
        max_length=20,
    )

    def __init__(self, match_record: MatchRecord, excel_manager: ExcelManager) -> None:
        super().__init__(title=f"Edit {match_record.match_id}")
        self.match_record = match_record
        self.excel_manager = excel_manager

        if match_record.result in (MatchResult.AWAY_WIN, MatchResult.LOSS):
            home_list = [p for p in match_record.player_stats if p.result in (MatchResult.LOSS, MatchResult.AWAY_WIN)]
            away_list = [p for p in match_record.player_stats if p.result in (MatchResult.WIN, MatchResult.HOME_WIN)]
        elif match_record.result == MatchResult.DRAW:
            half = max(1, len(match_record.player_stats) // 2)
            home_list = match_record.player_stats[:half]
            away_list = match_record.player_stats[half:]
        else:
            home_list = [p for p in match_record.player_stats if p.result in (MatchResult.WIN, MatchResult.HOME_WIN)]
            away_list = [p for p in match_record.player_stats if p.result in (MatchResult.LOSS, MatchResult.AWAY_WIN)]

        hs, a_s = extract_match_scores(match_record)
        self.home_stats_input.default = "\n".join(f"{p.player}, {p.goals}, {p.assists}" for p in home_list)
        self.away_stats_input.default = "\n".join(f"{p.player}, {p.goals}, {p.assists}" for p in away_list)
        self.scores_input.default = f"{hs}, {a_s}"
        self.result_input.default = match_record.result.value
        self._old_goals = (_goals(home_list), _goals(away_list))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        new_home_c, home_errs = parse_modal_candidate_lines(self.home_stats_input.value, prefix="Home")
        new_away_c, away_errs = parse_modal_candidate_lines(self.away_stats_input.value, prefix="Away")
        all_errors = home_errs + away_errs
        if all_errors:
            await interaction.response.send_message(
                "❌ **Validation Errors:**\n" + "\n".join(all_errors[:5]),
                ephemeral=True,
            )
            return

        if len(new_home_c) < 2 or len(new_away_c) < 2:
            await interaction.response.send_message(
                f"❌ Co-op matches require at least 2 players in both Home and Away teams (got {len(new_home_c)} Home vs {len(new_away_c)} Away).",
                ephemeral=True,
            )
            return

        if len(new_home_c) != len(new_away_c):
            await interaction.response.send_message(
                f"❌ Home and Away teams must have an equal number of players (got {len(new_home_c)} Home vs {len(new_away_c)} Away). It cannot be unequal.",
                ephemeral=True,
            )
            return

        duplicate = duplicate_player_error(new_home_c + new_away_c)
        if duplicate:
            await interaction.response.send_message(f"❌ {duplicate}", ephemeral=True)
            return

        scores_val, res_val = follow_edited_goals(
            self.scores_input.value.strip(),
            self.result_input.value.strip(),
            self.scores_input.default or "",
            self.result_input.default or "",
            self._old_goals,
            (_goals(new_home_c), _goals(new_away_c)),
        )
        try:
            h_score, a_score, res = _parse_scores_and_result(scores_val, res_val, new_home_c, new_away_c)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        if res in (MatchResult.HOME_WIN, MatchResult.WIN):
            h_outcome, a_outcome = MatchResult.WIN, MatchResult.LOSS
        elif res in (MatchResult.AWAY_WIN, MatchResult.LOSS):
            h_outcome, a_outcome = MatchResult.LOSS, MatchResult.WIN
        else:
            h_outcome = a_outcome = MatchResult.DRAW

        updated_stats = [
            PlayerStat(player=c.player, goals=c.goals, assists=c.assists, result=h_outcome)
            for c in new_home_c
        ] + [
            PlayerStat(player=a.player, goals=a.goals, assists=a.assists, result=a_outcome)
            for a in new_away_c
        ]

        h_names = " & ".join(c.player for c in new_home_c) or "Home"
        a_names = " & ".join(a.player for a in new_away_c) or "Away"
        updated_record = MatchRecord(
            match_id=self.match_record.match_id,
            date=self.match_record.date,
            result=res,
            submitted_by=self.match_record.submitted_by,
            screenshot_ref=self.match_record.screenshot_ref,
            notes=f"Score: {h_names} {h_score} - {a_score} {a_names} ({res.value})",
            player_stats=updated_stats,
        )

        # Writing the workbook can take longer than Discord's 3 seconds
        await interaction.response.defer(thinking=True)
        try:
            ok = await self.excel_manager.update_match(updated_record)
        except PermissionError:
            await interaction.followup.send(
                "⚠️ The workbook is open in another program, so nothing was changed. Close it and try again.",
                ephemeral=True,
            )
            return
        if not ok:
            await interaction.followup.send(
                f"❌ Match **{self.match_record.match_id}** was not found in the workbook.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title=f"✅ Match Updated — {updated_record.match_id}",
            description=f"{format_match_scoreline(updated_record)}\n\nResult: **{res.value}** • Leaderboard recalculated.",
            color=discord.Color.green(),
            timestamp=datetime.now(),
        )
        await interaction.followup.send(embed=embed)


class SayModal(discord.ui.Modal, title="Speak as Bot"):
    """Modal for typing and dispatching messages as the bot."""

    message_input = discord.ui.TextInput(
        label="Message to Send",
        style=discord.TextStyle.paragraph,
        placeholder="Type what you want the bot to say...",
        required=True,
        max_length=2000,
    )

    reply_to_input = discord.ui.TextInput(
        label="Reply to Message ID or Link (Optional)",
        style=discord.TextStyle.short,
        placeholder="Paste a Message ID or Message Link, or leave empty",
        required=False,
        max_length=150,
    )

    def __init__(self, target_channel: discord.abc.Messageable, default_reply_to: Optional[str] = None) -> None:
        super().__init__()
        self.target_channel = target_channel
        if default_reply_to:
            self.reply_to_input.default = default_reply_to.strip()

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        content = self.message_input.value.strip()
        reply_ref_raw = self.reply_to_input.value.strip()

        reply_message = None
        if reply_ref_raw:
            m = re.search(r"(\d{15,22})", reply_ref_raw)
            if m:
                msg_id = int(m.group(1))
                try:
                    if hasattr(self.target_channel, "fetch_message"):
                        reply_message = await self.target_channel.fetch_message(msg_id)
                except Exception:
                    reply_message = None

        try:
            if reply_message:
                await reply_message.reply(content)
            else:
                await self.target_channel.send(content)
            await interaction.followup.send("✅ Message sent as bot!", ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f"❌ Failed to send message: {exc}", ephemeral=True)


def parse_fair_team_names(raw_names: str) -> List[str]:
    """Splits comma, newline, or ampersand separated player names cleanly."""
    if not raw_names:
        return []
    parts = re.split(r"[\n,]+|\s+(?:and|&|\+)\s*", raw_names.strip(), flags=re.IGNORECASE)
    return [p.strip() for p in parts if p.strip()]


def build_fair_teams_embed(split: dict, player_count: int) -> discord.Embed:
    """Builds the Discord embed displaying balanced co-op teams with designated captains."""
    mode_label = {4: "2v2", 5: "3v2", 6: "3v3"}.get(player_count, f"{len(split['team_a'])}v{len(split['team_b'])}")
    embed = discord.Embed(
        title=f"⚖️ Fair Teams ({mode_label} — {player_count} Players)",
        description=f"Power Difference: **{split['rating_diff']:.2f}** pts\n",
        color=discord.Color.blue(),
        timestamp=datetime.now(),
    )

    def _fmt_side(players: List[dict], leader_info: Optional[dict] = None) -> str:
        lines = []
        leader_info = leader_info or {}
        is_tied = leader_info.get("is_tied", False)
        tied_players = [p.lower() for p in leader_info.get("tied_players", [])]
        leader_name = leader_info.get("leader")

        for p in players:
            name = p["player"]
            ovr = int(round(p["rating"]))
            tag = " (Unranked)" if p.get("is_unranked") else ""

            if not is_tied and leader_name and name.lower() == leader_name.lower():
                lines.append(f"• **{name} (leader)** — {ovr} OVR{tag}")
            elif is_tied and name.lower() in tied_players:
                lines.append(f"• **{name}** — {ovr} OVR{tag} *(Leader: At Random)*")
            else:
                lines.append(f"• **{name}** — {ovr} OVR{tag}")

        if not is_tied and leader_name:
            lines.append(f"\n👑 **Leader:** **{leader_name}**")
        elif is_tied:
            lines.append("\n🎲 **Leader:** **At random** *(Tied in leaderboard & OVR)*")

        return "\n\n".join(lines)

    embed.add_field(
        name=f"🔵 Team A (Avg OVR: {round(split['team_a_rating'] / len(split['team_a']), 1)})",
        value=_fmt_side(split["team_a"], split.get("team_a_leader")),
        inline=True,
    )
    embed.add_field(
        name=f"🔴 Team B (Avg OVR: {round(split['team_b_rating'] / len(split['team_b']), 1)})",
        value=_fmt_side(split["team_b"], split.get("team_b_leader")),
        inline=True,
    )
    embed.set_footer(text="Balanced by Card OVR & Captain Leaderboard • Opposing Leaders Split")
    return embed


class FairTeamsModal(discord.ui.Modal):
    """Modal prompting user to enter 4, 5, or 6 player names for team balancing."""

    def __init__(self, expected_count: int, excel_manager: ExcelManager) -> None:
        super().__init__(title=f"Fair Teams — Enter {expected_count} Players")
        self.expected_count = expected_count
        self.excel_manager = excel_manager

        sample_names = ["Suri", "Skan", "Ashy", "Annie", "Azlan", "Jonny"][:expected_count]
        self.names_input = discord.ui.TextInput(
            label=f"Enter {expected_count} Player Names (comma or new line)",
            style=discord.TextStyle.paragraph,
            placeholder=", ".join(sample_names),
            required=True,
            max_length=300,
        )
        self.add_item(self.names_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw_names = parse_fair_team_names(self.names_input.value)
        if len(raw_names) != self.expected_count:
            await interaction.response.send_message(
                f"❌ You selected **{self.expected_count}** players, but entered **{len(raw_names)}**. Please enter exactly {self.expected_count} player names.",
                ephemeral=True,
            )
            return

        records = await self.excel_manager.get_leaderboard_from_sheet()
        all_matches = await self.excel_manager.get_all_matches()
        try:
            split = generate_fair_teams(raw_names, records, matches=all_matches)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        embed = build_fair_teams_embed(split, self.expected_count)
        await interaction.response.send_message(embed=embed)


class DeleteConfirmView(discord.ui.View):
    """Confirmation dialog before executing destructive match deletion."""

    def __init__(
        self,
        submitting_user_id: int,
        match_id: str,
        excel_manager: ExcelManager,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.submitting_user_id = submitting_user_id
        self.match_id = match_id
        self.excel_manager = excel_manager

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.submitting_user_id:
            await interaction.response.send_message("❌ You cannot authorize this deletion.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Confirm Deletion", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def confirm_delete(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            deleted = await self.excel_manager.delete_match(self.match_id)
        except PermissionError:
            await interaction.followup.send(
                "⚠️ The workbook is open in another program, so nothing was deleted. Close it and click **Confirm** again.",
                ephemeral=True,
            )
            return

        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

        if deleted:
            embed = discord.Embed(
                title="🗑️ Match Deleted",
                description=f"Match **{self.match_id}** was permanently removed. All player stats and leaderboard were automatically recalculated in Excel.",
                color=discord.Color.red(),
            )
            LOGGER.info("Admin %s deleted match %s", interaction.user.name, self.match_id)
            await interaction.edit_original_response(content=None, embed=embed, view=self)
        else:
            await interaction.edit_original_response(
                content=f"❌ Match **{self.match_id}** could not be found or was already deleted.",
                embed=None,
                view=self,
            )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="↩️")
    async def cancel_delete(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

        await interaction.response.edit_message(
            content="Deletion cancelled. Match remains intact.", embed=None, view=self
        )


class DeleteAllConfirmView(discord.ui.View):
    """Confirmation dialog before wiping all match data."""

    def __init__(
        self,
        submitting_user_id: int,
        excel_manager: ExcelManager,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.submitting_user_id = submitting_user_id
        self.excel_manager = excel_manager

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.submitting_user_id:
            await interaction.response.send_message("❌ You cannot authorize this action.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Confirm Delete All", style=discord.ButtonStyle.danger, emoji="💥")
    async def confirm_delete_all(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            count = await self.excel_manager.delete_all_matches()
        except PermissionError:
            await interaction.followup.send(
                "⚠️ The workbook is open in another program, so nothing was deleted. Close it and click **Confirm** again.",
                ephemeral=True,
            )
            return

        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

        embed = discord.Embed(
            title="💥 All Match Data Deleted",
            description=f"Successfully wiped all **{count}** match records and associated statistics from the workbook.",
            color=discord.Color.red(),
        )
        LOGGER.info("Admin %s executed delete_all_matches (%d matches wiped)", interaction.user.name, count)
        await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="↩️")
    async def cancel_delete(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

        await interaction.response.edit_message(
            content="Action cancelled. All match records remain intact.", embed=None, view=self
        )


class DeleteLatestPasswordModal(discord.ui.Modal, title="Authorize Deleting Latest Match"):
    """Modal for confirming admin password before deleting the latest match."""

    password_input = discord.ui.TextInput(
        label="Admin Password",
        style=discord.TextStyle.short,
        placeholder="Enter the admin password to confirm deletion",
        required=True,
        min_length=1,
        max_length=100,
    )

    def __init__(self, excel_manager: ExcelManager, config: BotConfig) -> None:
        super().__init__()
        self.excel_manager = excel_manager
        self.config = config

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not is_user_admin(interaction, self.config):
            await interaction.response.send_message(
                "❌ You do not have permission to delete match records. Only server admins or the designated admin role can perform deletions.",
                ephemeral=True,
            )
            return

        if self.password_input.value.strip() != self.config.delete_password:
            await interaction.response.send_message(
                "❌ Invalid password. Action unauthorized.",
                ephemeral=True,
            )
            return

        all_matches = await self.excel_manager.get_all_matches()
        if not all_matches:
            await interaction.response.send_message(
                "📋 No matches recorded yet in the workbook to delete.",
                ephemeral=True,
            )
            return

        latest_match = all_matches[-1]
        embed = build_latest_match_embed(
            latest_match,
            title_prefix="⚠️ Confirm Delete Latest Match",
            color=discord.Color.red(),
        )
        embed.add_field(
            name="⚠️ Permanent Deletion",
            value=(
                f"Are you sure you want to permanently delete latest match `{latest_match.match_id}`?\n"
                "All player statistics, totals, and leaderboard ranks will be recalculated automatically."
            ),
            inline=False,
        )

        view = DeleteConfirmView(
            submitting_user_id=interaction.user.id,
            match_id=latest_match.match_id,
            excel_manager=self.excel_manager,
        )
        await interaction.response.send_message(
            content="⚠️ **Please confirm if you want to permanently delete this latest match:**",
            embed=embed,
            view=view,
            ephemeral=True,
        )


def register_commands(
    tree: app_commands.CommandTree,
    config: BotConfig,
    excel_manager: ExcelManager,
) -> None:
    """Registers eFootball slash commands to the bot command tree."""

    async def player_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> List[app_commands.Choice[str]]:
        """Provides clickable dropdown list of registered players from Excel and alias map."""
        candidates: Dict[str, str] = {}
        for canonical_name in registered_players():
            candidates[canonical_name.lower()] = canonical_name
        try:
            records = await excel_manager.get_leaderboard_from_sheet()
            for r in records:
                p = str(r.get("player", "")).strip()
                if p:
                    candidates[p.lower()] = p
        except Exception:
            pass

        query = current.strip().lower()
        sorted_names = sorted(candidates.values(), key=lambda n: n.lower())
        return [
            app_commands.Choice(name=name, value=name)
            for name in sorted_names
            if not query or query in name.lower()
        ][:25]

    # 1. /add-match-image
    @tree.command(
        name="add-match-image",
        description="Submit eFootball post-match screenshot(s) to record player stats.",
    )
    @app_commands.describe(
        image="1st Image / Home team screenshot (paste Ctrl+V or upload)",
        image2="2nd Image / Away team screenshot (paste Ctrl+V or upload) - optional",
        home_team="Home team name (optional, default: Home)",
        away_team="Away team name (optional, default: Away)",
        home_score="Home score (optional; auto-set to extracted goals from 1st image)",
        away_score="Away score (optional; auto-set to extracted goals from 2nd image if provided)",
        result="Match outcome (Home Win, Away Win, or Draw; auto-calculated from scores if omitted)",
        image_url="Or paste direct image URL for Home team (optional)",
        image2_url="Or paste direct image URL for Away team (optional)",
    )
    @app_commands.choices(
        result=[
            app_commands.Choice(name="Home Win", value="Home Win"),
            app_commands.Choice(name="Away Win", value="Away Win"),
            app_commands.Choice(name="Draw", value="Draw"),
        ]
    )
    async def add_match_image(
        interaction: discord.Interaction,
        image: Optional[discord.Attachment] = None,
        image2: Optional[discord.Attachment] = None,
        home_team: Optional[str] = "Home",
        away_team: Optional[str] = "Away",
        home_score: Optional[int] = None,
        away_score: Optional[int] = None,
        result: Optional[app_commands.Choice[str]] = None,
        image_url: Optional[str] = None,
        image2_url: Optional[str] = None,
    ) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        # Check that at least one image source was provided
        if image is None and not image_url:
            await interaction.response.send_message(
                "❌ Please attach an image or provide an `image_url` for the 1st image (Home team). You can paste directly with Ctrl+V into Discord!",
                ephemeral=True,
            )
            return

        # Immediate deferral to ensure Discord interaction does not time out during processing
        await interaction.response.defer(ephemeral=True)

        temp_dir = Path(tempfile.gettempdir()) / "efootball_ocr"
        temp_dir.mkdir(parents=True, exist_ok=True)

        suffix_1 = Path(image.filename).suffix if image else ".png"
        temp_file_1 = temp_dir / f"upload_1_{interaction.id}{suffix_1}"
        temp_file_2: Optional[Path] = None

        try:
            # 1. Download & Validate Image 1 (Home Team)
            valid1, val_err1 = await download_image_source(
                image, image_url, temp_file_1, config.max_image_bytes
            )
            if not valid1:
                await interaction.followup.send(f"❌ Invalid 1st image (Home): {val_err1}", ephemeral=True)
                return

            image_hash_1 = compute_file_sha256(temp_file_1)
            is_duplicate = image_hash_1 in RECENT_IMAGE_HASHES

            ocr_1 = await asyncio.to_thread(
                extract_player_stats_from_screenshot,
                temp_file_1,
                tesseract_cmd=config.tesseract_cmd,
                groq_api_key=config.groq_api_key,
                groq_model=config.groq_vision_model,
            )
            home_candidates = list(ocr_1.candidates)

            # 2. Download & Process Image 2 (Away Team, if provided)
            away_candidates: List[OCRPlayerCandidate] = []
            has_image_2 = (image2 is not None) or bool(image2_url and image2_url.strip())
            ocr_2_success = True
            ocr_2_err = None

            if has_image_2:
                suffix_2 = Path(image2.filename).suffix if image2 else ".png"
                temp_file_2 = temp_dir / f"upload_2_{interaction.id}{suffix_2}"
                valid2, val_err2 = await download_image_source(
                    image2, image2_url, temp_file_2, config.max_image_bytes
                )
                if valid2:
                    ocr_2 = await asyncio.to_thread(
                        extract_player_stats_from_screenshot,
                        temp_file_2,
                        tesseract_cmd=config.tesseract_cmd,
                        groq_api_key=config.groq_api_key,
                        groq_model=config.groq_vision_model,
                    )
                    away_candidates = list(ocr_2.candidates)
                    ocr_2_success = ocr_2.success
                    ocr_2_err = ocr_2.error_reason
                else:
                    ocr_2_success = False
                    ocr_2_err = f"not read ({val_err2})"

            # 3. Parse and map player names from team parameters (e.g. "S1 and S2")
            parsed_home = parse_players_from_team_param(home_team)
            parsed_away = parse_players_from_team_param(away_team)

            # If only 1 image provided and user put their players in away_team, map image 1 to away team
            if not has_image_2 and parsed_away and (not parsed_home or (home_team and home_team.strip().lower() in ("home", "xi"))):
                away_candidates = home_candidates
                home_candidates = []

            # Assign parsed home player names
            if parsed_home:
                for idx, p_name in enumerate(parsed_home):
                    if idx < len(home_candidates):
                        home_candidates[idx].player = p_name
                    else:
                        home_candidates.append(
                            OCRPlayerCandidate(player=p_name, goals=0, assists=0, confidence_note="From command parameter")
                        )

            # Assign parsed away player names
            if parsed_away:
                for idx, p_name in enumerate(parsed_away):
                    if idx < len(away_candidates):
                        away_candidates[idx].player = p_name
                    else:
                        away_candidates.append(
                            OCRPlayerCandidate(player=p_name, goals=0, assists=0, confidence_note="From command parameter")
                        )

            extracted_home_goals = sum(c.goals for c in home_candidates)
            extracted_away_goals = sum(c.goals for c in away_candidates)

            final_home_score = home_score if home_score is not None else extracted_home_goals
            final_away_score = away_score if away_score is not None else extracted_away_goals

            # 4. Determine Result:
            # Home Win, Away Win, or Draw
            if result and result.value:
                final_result = MatchResult.from_str(result.value)
            else:
                if final_home_score > final_away_score:
                    final_result = MatchResult.HOME_WIN
                elif final_home_score < final_away_score:
                    final_result = MatchResult.AWAY_WIN
                else:
                    final_result = MatchResult.DRAW

            error_notice = None
            if not ocr_1.success:
                error_notice = ocr_1.error_reason or "OCR could not detect all statistics in Image 1."
            if has_image_2 and not ocr_2_success:
                msg2 = f"Image 2: {ocr_2_err or 'OCR issues'}"
                error_notice = f"{error_notice}\n{msg2}" if error_notice else msg2

            if is_duplicate:
                duplicate_msg = "⚠️ This exact screenshot appears to have already been submitted recently."
                error_notice = f"{duplicate_msg}\n{error_notice}" if error_notice else duplicate_msg

            if len(home_candidates) < 2 or len(away_candidates) < 2 or len(home_candidates) != len(away_candidates):
                roster_msg = f"⚠️ Roster Filter: Co-op matches require ≥2 players per team and equal team sizes ({len(home_candidates)} Home vs {len(away_candidates)} Away detected). Use **Edit Stats** to adjust before saving."
                error_notice = f"{roster_msg}\n{error_notice}" if error_notice else roster_msg

            # 5. Display interactive private preview (auto-select OCR top-row players as team, 1st = leader)
            if parsed_home:
                h_team_name = " & ".join(parsed_home)
            elif home_candidates:
                h_team_name = " & ".join(canonicalize_player_name(c.player) for c in home_candidates)
            else:
                h_team_name = home_team.strip() if home_team else "Home"

            if parsed_away:
                a_team_name = " & ".join(parsed_away)
            elif away_candidates:
                a_team_name = " & ".join(canonicalize_player_name(c.player) for c in away_candidates)
            else:
                a_team_name = away_team.strip() if away_team else "Away"

            preview_embed = build_preview_embed(
                candidates=home_candidates,
                result=final_result,
                home_team=h_team_name,
                away_team=a_team_name,
                home_score=final_home_score,
                away_score=final_away_score,
                away_candidates=away_candidates,
                error_note=error_notice,
            )

            score_note = f"Score: {h_team_name} {final_home_score} - {final_away_score} {a_team_name} ({final_result.value})"
            view = MatchPreviewView(
                submitting_user_id=interaction.user.id,
                candidates=home_candidates,
                result=final_result,
                excel_manager=excel_manager,
                image_hash=image_hash_1,
                home_team=h_team_name,
                away_team=a_team_name,
                home_score=final_home_score,
                away_score=final_away_score,
                away_candidates=away_candidates,
                notes=score_note,
                error_note=error_notice,
                config=config,
            )

            await interaction.followup.send(embed=preview_embed, view=view, ephemeral=True)

        finally:
            if temp_file_1.exists():
                try:
                    temp_file_1.unlink()
                except OSError:
                    pass
            if temp_file_2 and temp_file_2.exists():
                try:
                    temp_file_2.unlink()
                except OSError:
                    pass

    # 1b. /add-match-text
    @tree.command(
        name="add-match-text",
        description="Add a match by typing each player's Name, Goals, Assists; the score and result are worked out.",
    )
    async def add_match_text(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        modal = AddMatchTextModal(excel_manager=excel_manager, config=config)
        await interaction.response.send_modal(modal)

    # 2. /delete-match
    @tree.command(
        name="delete-match",
        description="Permanently delete a match record and associated player statistics.",
    )
    @app_commands.describe(
        match_id="The unique Match ID to delete (e.g. M-20261029-XXXXXX)",
        password="Admin authorization password",
    )
    async def delete_match(interaction: discord.Interaction, match_id: str, password: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        if not is_user_admin(interaction, config):
            await interaction.response.send_message(
                "❌ You do not have permission to delete match records. Only server admins or the designated admin role can perform deletions.",
                ephemeral=True,
            )
            return

        if password.strip() != config.delete_password:
            await interaction.response.send_message(
                "❌ Invalid password. Action unauthorized.",
                ephemeral=True,
            )
            return

        clean_id = match_id.strip()
        existing = await excel_manager.get_match(clean_id)
        if not existing:
            await interaction.response.send_message(
                f"❌ Match **{clean_id}** does not exist in the workbook.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title="⚠️ Confirm Match Deletion",
            description=(
                f"Are you sure you want to permanently delete match **{clean_id}**?\n"
                f"**Date:** {existing.date}\n"
                f"**Result:** {existing.result.value}\n"
                f"**Players:** {', '.join(p.player for p in existing.player_stats)}\n\n"
                "This action cannot be undone and will recalculate all player career aggregates."
            ),
            color=discord.Color.red(),
        )

        view = DeleteConfirmView(
            submitting_user_id=interaction.user.id,
            match_id=clean_id,
            excel_manager=excel_manager,
        )
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    # 2b. /delete-all
    @tree.command(
        name="delete-all",
        description="Permanently delete all matches and wipe stats from the workbook (Password protected).",
    )
    @app_commands.describe(password="Admin authorization password")
    async def delete_all(interaction: discord.Interaction, password: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        if not is_user_admin(interaction, config):
            await interaction.response.send_message(
                "❌ You do not have permission to delete match records. Only server admins or the designated admin role can perform deletions.",
                ephemeral=True,
            )
            return

        if password.strip() != config.delete_password:
            await interaction.response.send_message(
                "❌ Invalid password. Action unauthorized.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title="⚠️ Confirm Wipe All Match Data",
            description=(
                "**DANGER:** Are you sure you want to permanently delete **ALL** match records and player statistics from the workbook?\n\n"
                "This action cannot be undone. All career statistics, goals, assists, and leaderboards will be wiped clean."
            ),
            color=discord.Color.red(),
        )

        view = DeleteAllConfirmView(
            submitting_user_id=interaction.user.id,
            excel_manager=excel_manager,
        )
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    # 2c. /delete-latest
    @tree.command(
        name="delete-latest",
        description="Permanently delete the latest recorded match (Requires admin password).",
    )
    @app_commands.describe(
        password="Admin authorization password (leave empty to open password prompt)",
    )
    async def delete_latest(interaction: discord.Interaction, password: Optional[str] = None) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        if not is_user_admin(interaction, config):
            await interaction.response.send_message(
                "❌ You do not have permission to delete match records. Only server admins or the designated admin role can perform deletions.",
                ephemeral=True,
            )
            return

        if password is None:
            modal = DeleteLatestPasswordModal(excel_manager=excel_manager, config=config)
            await interaction.response.send_modal(modal)
            return

        if password.strip() != config.delete_password:
            await interaction.response.send_message(
                "❌ Invalid password. Action unauthorized.",
                ephemeral=True,
            )
            return

        all_matches = await excel_manager.get_all_matches()
        if not all_matches:
            await interaction.response.send_message(
                "📋 No matches recorded yet in the workbook to delete.",
                ephemeral=True,
            )
            return

        latest_match = all_matches[-1]
        embed = build_latest_match_embed(
            latest_match,
            title_prefix="⚠️ Confirm Delete Latest Match",
            color=discord.Color.red(),
        )
        embed.add_field(
            name="⚠️ Permanent Deletion",
            value=(
                f"Are you sure you want to permanently delete latest match `{latest_match.match_id}`?\n"
                "All player statistics, totals, and leaderboard ranks will be recalculated automatically."
            ),
            inline=False,
        )

        view = DeleteConfirmView(
            submitting_user_id=interaction.user.id,
            match_id=latest_match.match_id,
            excel_manager=excel_manager,
        )
        await interaction.response.send_message(
            content="⚠️ **Please confirm if you want to permanently delete this latest match:**",
            embed=embed,
            view=view,
            ephemeral=True,
        )

    # 3. /leaderboard, /2v2leaderboard, /3v3leaderboard
    LEADERBOARD_CHOICES = [
        app_commands.Choice(name="Goals", value=LeaderboardCategory.GOALS.value),
        app_commands.Choice(name="Assists", value=LeaderboardCategory.ASSISTS.value),
        app_commands.Choice(name="G/A (Goals + Assists)", value=LeaderboardCategory.GA.value),
        app_commands.Choice(name="Wins", value=LeaderboardCategory.WINS.value),
        app_commands.Choice(name="Losses", value=LeaderboardCategory.LOSSES.value),
        app_commands.Choice(name="Win rate", value=LeaderboardCategory.WIN_RATE.value),
        app_commands.Choice(name="Matches played", value=LeaderboardCategory.MATCHES_PLAYED.value),
        app_commands.Choice(name="GPG (Goals Per Game)", value=LeaderboardCategory.GPG.value),
        app_commands.Choice(name="APG (Assists Per Game)", value=LeaderboardCategory.APG.value),
        app_commands.Choice(name="GAPG (G/A Per Game)", value=LeaderboardCategory.GAPG.value),
        app_commands.Choice(name="Hattrick (3+ goals in a game)", value=LeaderboardCategory.HATTRICK.value),
        app_commands.Choice(name="Clean Sheets (0 goals conceded)", value=LeaderboardCategory.CLEAN_SHEETS.value),
    ]

    async def _execute_leaderboard_command(
        interaction: discord.Interaction,
        category: app_commands.Choice[str],
        mode: str = "combined",
    ) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        if mode in ("2v2", "3v3"):
            required_players = 4 if mode == "2v2" else 6
            all_matches = await excel_manager.get_all_matches()
            filtered_matches = [m for m in all_matches if len(m.player_stats) == required_players]
            if not filtered_matches:
                await interaction.followup.send(
                    f"📋 No {mode} matches ({required_players} players) have been recorded yet.",
                )
                return
            flat_stats = [p for m in filtered_matches for p in m.player_stats]
            aggregates = calculate_player_aggregates(flat_stats, matches=filtered_matches)
            records = [
                {
                    "player": rec.player,
                    "matches_played": rec.matches_played,
                    "goals": rec.goals,
                    "assists": rec.assists,
                    "ga": rec.ga,
                    "hattricks": rec.hattricks,
                    "clean_sheets": rec.clean_sheets,
                    "wins": rec.wins,
                    "losses": rec.losses,
                    "draws": rec.draws,
                    "win_rate": rec.win_rate,
                    "loss_rate": rec.loss_rate,
                    "gpg": rec.gpg,
                    "apg": rec.apg,
                    "gapg": rec.gapg,
                }
                for rec in aggregates.values()
            ]
            title_prefix = f"📊 {mode.upper()} Leaderboard"
        else:
            records = await excel_manager.get_leaderboard_from_sheet()
            if not records:
                await interaction.followup.send(
                    "📋 No match statistics have been recorded yet in Excel. Use `/add-match-image` or `/add-match-text` to record a match!",
                )
                return
            title_prefix = "📊 Co-op Leaderboard"

        raw_val = category.value if hasattr(category, "value") else str(category)
        cat_enum = LeaderboardCategory.from_str(raw_val)

        if cat_enum == LeaderboardCategory.GOALS:
            records.sort(key=lambda r: (r["goals"], r["ga"], r["assists"], r["matches_played"]), reverse=True)
        elif cat_enum == LeaderboardCategory.ASSISTS:
            records.sort(key=lambda r: (r["assists"], r["ga"], r["goals"], r["matches_played"]), reverse=True)
        elif cat_enum == LeaderboardCategory.GA:
            records.sort(key=lambda r: (r["ga"], r["goals"], r["assists"], r["matches_played"]), reverse=True)
        elif cat_enum == LeaderboardCategory.WINS:
            records.sort(key=lambda r: (r["wins"], r["win_rate"], r["matches_played"]), reverse=True)
        elif cat_enum == LeaderboardCategory.LOSSES:
            records.sort(key=lambda r: (r["losses"], r["loss_rate"], r["matches_played"]), reverse=True)
        elif cat_enum == LeaderboardCategory.DRAWS:
            records.sort(key=lambda r: (r["draws"], r["matches_played"]), reverse=True)
        elif cat_enum == LeaderboardCategory.WIN_RATE:
            records.sort(key=lambda r: (r["win_rate"], r["wins"], r["matches_played"]), reverse=True)
        elif cat_enum == LeaderboardCategory.MATCHES_PLAYED:
            records.sort(key=lambda r: (r["matches_played"], r["wins"], r["goals"]), reverse=True)
        elif cat_enum == LeaderboardCategory.GPG:
            records.sort(key=lambda r: (r["gpg"], r["goals"], r["matches_played"]), reverse=True)
        elif cat_enum == LeaderboardCategory.APG:
            records.sort(key=lambda r: (r["apg"], r["assists"], r["matches_played"]), reverse=True)
        elif cat_enum == LeaderboardCategory.GAPG:
            records.sort(key=lambda r: (r["gapg"], r["ga"], r["matches_played"]), reverse=True)
        elif cat_enum == LeaderboardCategory.HATTRICK:
            records.sort(key=lambda r: (r.get("hattricks", 0), r["goals"], r["matches_played"]), reverse=True)
        elif cat_enum == LeaderboardCategory.CLEAN_SHEETS:
            records.sort(
                key=lambda r: (r.get("clean_sheets", 0), r["wins"], r["win_rate"], r["matches_played"]),
                reverse=True,
            )
        else:
            records.sort(key=lambda r: (r["goals"], r["assists"]), reverse=True)

        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for rank, r in enumerate(records, start=1):
            badge = medals[rank - 1] if rank <= 3 else f"**#{rank}**"

            if cat_enum == LeaderboardCategory.GOALS:
                stat_str = f"**{r['goals']}** goals"
            elif cat_enum == LeaderboardCategory.ASSISTS:
                stat_str = f"**{r['assists']}** assists"
            elif cat_enum == LeaderboardCategory.GA:
                stat_str = f"**{r['ga']}** G/A"
            elif cat_enum == LeaderboardCategory.WINS:
                stat_str = f"**{r['wins']}** wins"
            elif cat_enum == LeaderboardCategory.LOSSES:
                stat_str = f"**{r['losses']}** losses"
            elif cat_enum == LeaderboardCategory.DRAWS:
                stat_str = f"**{r['draws']}** draws"
            elif cat_enum == LeaderboardCategory.WIN_RATE:
                stat_str = f"**{r['win_rate']:.1f}%**"
            elif cat_enum == LeaderboardCategory.MATCHES_PLAYED:
                stat_str = f"**{r['matches_played']}** matches"
            elif cat_enum == LeaderboardCategory.GPG:
                stat_str = f"**{r['gpg']:.2f}** GPG"
            elif cat_enum == LeaderboardCategory.APG:
                stat_str = f"**{r['apg']:.2f}** APG"
            elif cat_enum == LeaderboardCategory.GAPG:
                stat_str = f"**{r['gapg']:.2f}** GAPG"
            elif cat_enum == LeaderboardCategory.HATTRICK:
                ht = r.get("hattricks", 0)
                stat_str = f"**{ht}** {'hattrick' if ht == 1 else 'hattricks'}"
            elif cat_enum == LeaderboardCategory.CLEAN_SHEETS:
                cs = r.get("clean_sheets", 0)
                stat_str = f"**{cs}** {'clean sheet' if cs == 1 else 'clean sheets'}"
            else:
                stat_str = f"**{r['goals']}** goals"

            lines.append(f"{badge} **{r['player']}** — {stat_str}")

        pages = build_paginated_embeds_from_lines(
            lines=lines,
            title=f"{title_prefix} — {cat_enum.value}",
            color=discord.Color.gold(),
            page_size=5,
            footer_prefix=f"Total registered teammates: {len(records)} • Sorted by {cat_enum.value}",
        )
        if len(pages) > 1:
            view = EmbedPaginationView(pages, author_id=interaction.user.id, custom_prefix=f"lb_{mode}")
            await interaction.followup.send(embed=pages[0], view=view)
        else:
            await interaction.followup.send(embed=pages[0])

    @tree.command(
        name="leaderboard",
        description="Display combined group leaderboard rankings for a selected performance category.",
    )
    @app_commands.describe(category="Ranking category to sort players by")
    @app_commands.choices(category=LEADERBOARD_CHOICES)
    async def leaderboard(
        interaction: discord.Interaction,
        category: app_commands.Choice[str],
    ) -> None:
        await _execute_leaderboard_command(interaction, category, mode="combined")

    @tree.command(
        name="2v2leaderboard",
        description="Display 2v2-only (4-player matches) leaderboard rankings for a selected category.",
    )
    @app_commands.describe(category="Ranking category to sort players by")
    @app_commands.choices(category=LEADERBOARD_CHOICES)
    async def leaderboard_2v2(
        interaction: discord.Interaction,
        category: app_commands.Choice[str],
    ) -> None:
        await _execute_leaderboard_command(interaction, category, mode="2v2")

    @tree.command(
        name="3v3leaderboard",
        description="Display 3v3-only (6-player matches) leaderboard rankings for a selected category.",
    )
    @app_commands.describe(category="Ranking category to sort players by")
    @app_commands.choices(category=LEADERBOARD_CHOICES)
    async def leaderboard_3v3(
        interaction: discord.Interaction,
        category: app_commands.Choice[str],
    ) -> None:
        await _execute_leaderboard_command(interaction, category, mode="3v3")

    # 4. /record
    @tree.command(
        name="record",
        description="View career statistics and performance rates for a specific player.",
    )
    @app_commands.describe(player="Select player from list")
    @app_commands.autocomplete(player=player_autocomplete)
    async def record(interaction: discord.Interaction, player: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        records = await excel_manager.get_leaderboard_from_sheet()
        canonical = canonicalize_player_name(player)
        p_record = next(
            (r for r in records if r["player"].lower() == canonical.lower() or r["player"].lower() == player.lower()),
            None,
        )

        if not p_record:
            await interaction.response.send_message(
                f"❌ Player **{player}** was not found in Excel leaderboard. Use `/teammates` to see registered players.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title=f"📊 Career Record — {p_record['player']}",
            color=discord.Color.blue(),
            timestamp=datetime.now(),
        )
        embed.add_field(name="Matches Played", value=str(p_record["matches_played"]), inline=True)
        embed.add_field(name="Goals", value=str(p_record["goals"]), inline=True)
        embed.add_field(name="Assists", value=str(p_record["assists"]), inline=True)
        embed.add_field(name="G/A (Goals + Assists)", value=str(p_record["ga"]), inline=True)
        embed.add_field(name="Hattricks (3+ Goals)", value=str(p_record.get("hattricks", 0)), inline=True)
        embed.add_field(name="Clean Sheets", value=str(p_record.get("clean_sheets", 0)), inline=True)
        embed.add_field(name="Goals Per Game (GPG)", value=f"{p_record['gpg']:.2f}", inline=True)
        embed.add_field(name="Assists Per Game (APG)", value=f"{p_record['apg']:.2f}", inline=True)
        embed.add_field(name="G/A Per Game (GAPG)", value=f"{p_record['gapg']:.2f}", inline=True)
        embed.add_field(
            name="Match Results",
            value=f"**Wins:** {p_record['wins']} | **Losses:** {p_record['losses']}",
            inline=True,
        )
        embed.add_field(
            name="Performance Rates",
            value=(
                f"🟢 **Win Rate:** {p_record['win_rate']:.1f}%\n"
                f"🔴 **Loss Rate:** {p_record['loss_rate']:.1f}%"
            ),
            inline=True,
        )
        embed.set_footer(text="eFootball Co-op Statistics • Fetched from Excel")
        await interaction.response.send_message(embed=embed)

    # 5. /matches
    @tree.command(
        name="matches",
        description="List saved co-op match records with page navigation (5 per page by default).",
    )
    @app_commands.describe(limit="Matches per page (1 - 10, default 5)")
    async def matches(interaction: discord.Interaction, limit: Optional[int] = 5) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        page_size = max(1, min(limit or 5, 10))
        all_matches = await excel_manager.get_all_matches()

        if not all_matches:
            await interaction.response.send_message(
                "📋 No matches recorded yet. Submit your first screenshot with `/add-match-image`!",
                ephemeral=True,
            )
            return

        matches_desc = list(reversed(all_matches))
        view = MatchesPaginationView(matches_desc, author_id=interaction.user.id, page_size=page_size)
        embed = view.build_current_page_embed()
        if view.total_pages > 1:
            await interaction.response.send_message(embed=embed, view=view)
        else:
            await interaction.response.send_message(embed=embed)

    # 5b. /latest-match
    @tree.command(
        name="latest-match",
        description="Display detailed information, scoreline, and player statistics for the latest match.",
    )
    async def latest_match(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        all_matches = await excel_manager.get_all_matches()
        if not all_matches:
            await interaction.response.send_message(
                "📋 No matches recorded yet in the workbook. Submit your first screenshot with `/add-match-image`!",
                ephemeral=True,
            )
            return

        latest = all_matches[-1]
        embed = build_latest_match_embed(latest)
        await interaction.response.send_message(embed=embed)

    # 5c. /pundit
    @tree.command(
        name="pundit",
        description="Get a three-mode Pundit Desk review (Peter Drury praise, Roy Keane roast & Locker Room banter).",
    )
    @app_commands.describe(match_id="Optional Match ID to review (defaults to the latest match)")
    async def pundit(interaction: discord.Interaction, match_id: Optional[str] = None) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        all_matches = await excel_manager.get_all_matches()
        if not all_matches:
            await interaction.followup.send(
                "📋 No matches recorded yet in the workbook. Submit your first screenshot with `/add-match-image`!",
                ephemeral=True,
            )
            return

        target_match: Optional[MatchRecord] = None
        if match_id and match_id.strip():
            clean_id = match_id.strip().upper()
            target_match = next((m for m in all_matches if m.match_id.upper() == clean_id), None)
            if not target_match:
                await interaction.followup.send(
                    f"❌ Match **{match_id}** could not be found in the workbook.",
                    ephemeral=True,
                )
                return
        else:
            target_match = all_matches[-1]

        from ai_pundit import build_pundit_embed, generate_pundit_review

        scoreline = format_match_scoreline(target_match)
        review = await generate_pundit_review(
            target_match,
            scoreline=scoreline,
            api_key=config.groq_api_key,
            model=config.groq_vision_model,
        )
        embed = build_pundit_embed(review, target_match)
        await interaction.followup.send(embed=embed)

    # 6. /teammates
    @tree.command(
        name="teammates",
        description="List all registered teammates and their aggregate totals.",
    )
    async def teammates(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        records = await excel_manager.get_leaderboard_from_sheet()
        sorted_teammates = sorted(records, key=lambda r: r["player"].lower())

        if not sorted_teammates:
            await interaction.response.send_message(
                "👥 No teammates registered yet. Once matches are recorded, teammates will appear here.",
                ephemeral=True,
            )
            return

        lines = []
        for t in sorted_teammates:
            lines.append(
                f"• **{t['player']}**: {t['matches_played']} matches | {t['goals']} goals | {t['assists']} assists | G/A: {t['ga']} | {t['wins']}W / {t['losses']}L ({t['win_rate']:.1f}% WR)"
            )

        pages = build_paginated_embeds_from_lines(
            lines=lines,
            title=f"👥 Registered Teammates ({len(sorted_teammates)})",
            color=discord.Color.teal(),
            page_size=5,
            footer_prefix="Alphabetical order by name • Fetched from Excel",
        )
        if len(pages) > 1:
            view = EmbedPaginationView(pages, author_id=interaction.user.id, custom_prefix="teammates")
            await interaction.response.send_message(embed=pages[0], view=view)
        else:
            await interaction.response.send_message(embed=pages[0])

    def _build_weighted_award_pages(
        title: str,
        field_name: str,
        footer_text: str,
        rankings: List[dict],
        color: discord.Color,
        page_size: int = 5,
    ) -> List[discord.Embed]:
        winner = rankings[0]
        extra_winner_desc = ""
        if winner.get("potw_cards"):
            extra_winner_desc = f" · 🌟 **{winner['potw_cards']}** POTW Card(s)"

        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for rank, r in enumerate(rankings, start=1):
            badge = medals[rank - 1] if rank <= 3 else f"**#{rank}**"
            potw_str = f" · 🌟 {r['potw_cards']} POTW" if r.get("potw_cards") else ""
            lines.append(
                f"{badge} **{r['player']}** — **{r['score']:.2f}** pts "
                f"({r['goals']}G · {r['assists']}A · {r['wins']}W · {r['matches_played']} MP{potw_str})"
            )

        total_pages = max(1, (len(lines) + page_size - 1) // page_size)
        pages: List[discord.Embed] = []
        for p_idx in range(total_pages):
            start = p_idx * page_size
            end = min(start + page_size, len(lines))
            embed = discord.Embed(
                title=title + (f" (Page {p_idx + 1}/{total_pages})" if total_pages > 1 else ""),
                description=(
                    f"👑 **{winner['player']}** leads with **{winner['score']:.2f}** pts "
                    f"({winner['goals']}G, {winner['assists']}A, {winner['wins']}W in {winner['matches_played']} MP{extra_winner_desc})\n"
                ),
                color=color,
                timestamp=datetime.now(),
            )
            embed.add_field(name=field_name, value="\n\n".join(lines[start:end]), inline=False)
            footer = f"Page {p_idx + 1} of {total_pages} • {footer_text}" if total_pages > 1 else footer_text
            embed.set_footer(text=footer)
            pages.append(embed)
        return pages

    # 7. /potw
    @tree.command(
        name="potw",
        description="Show Player of the Week ranked by 0.4*Goals + 0.4*Assists + 0.2*Wins (Mon–Sun).",
    )
    @app_commands.describe(weeks_ago="0 for current week (default), 1 for last week, etc.")
    async def potw(interaction: discord.Interaction, weeks_ago: Optional[int] = 0) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        bounded_weeks = max(0, weeks_ago or 0)
        all_matches = await excel_manager.get_all_matches()
        rankings, week_start, week_end = calculate_potw_rankings(
            all_matches, weeks_ago=bounded_weeks
        )
        week_range = f"{week_start.strftime('%d %b')} – {week_end.strftime('%d %b %Y')}"

        if not rankings:
            await interaction.followup.send(
                f"📋 No matches recorded for week **{week_range}**.",
            )
            return

        pages = _build_weighted_award_pages(
            title=f"🏆 Player of the Week — {week_range}",
            field_name="Weekly Standings",
            footer_text="Score = 0.4×Goals + 0.4×Assists + 0.2×Wins • Mon–Sun Calendar Week",
            rankings=rankings,
            color=discord.Color.gold(),
        )

        winner_name = rankings[0]["player"]
        leaderboard_records = await excel_manager.get_leaderboard_from_sheet()
        totw_card = calculate_special_card_stats(
            winner_name, leaderboard_records, all_matches, card_type="TOTW"
        )
        card_file: Optional[discord.File] = None
        if totw_card:
            try:
                card_buf = render_fc27_card(totw_card)
                card_filename = f"TOTW_{_file_slug(winner_name)}.png"
                card_file = discord.File(card_buf, filename=card_filename)
                pages[0].set_image(url=f"attachment://{card_filename}")
            except Exception as card_err:
                LOGGER.warning("Could not render TOTW card: %s", card_err)

        send_kw: Dict[str, object] = {"embed": pages[0]}
        if card_file:
            send_kw["file"] = card_file
        if len(pages) > 1:
            send_kw["view"] = EmbedPaginationView(pages, author_id=interaction.user.id, custom_prefix="potw")
        await interaction.followup.send(**send_kw)

    # 8. /potm
    @tree.command(
        name="potm",
        description="Show Player of the Month ranked by 0.9*(0.4G + 0.4A + 0.2W) + 0.1*POTW Form.",
    )
    @app_commands.describe(months_ago="0 for current month (default), 1 for last month, etc.")
    async def potm(interaction: discord.Interaction, months_ago: Optional[int] = 0) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        bounded_months = max(0, months_ago or 0)
        all_matches = await excel_manager.get_all_matches()
        rankings, month_start, _ = calculate_potm_rankings(
            all_matches, months_ago=bounded_months
        )
        month_label = month_start.strftime("%B %Y")

        if not rankings:
            await interaction.followup.send(
                f"📋 No matches recorded for **{month_label}**.",
            )
            return

        pages = _build_weighted_award_pages(
            title=f"🏅 Player of the Month — {month_label}",
            field_name="Monthly Standings",
            footer_text="Score = 0.9×(0.4G + 0.4A + 0.2W) + 0.1×POTW Form • Calendar Month",
            rankings=rankings,
            color=discord.Color.orange(),
        )

        winner_name = rankings[0]["player"]
        leaderboard_records = await excel_manager.get_leaderboard_from_sheet()
        potm_card = calculate_special_card_stats(
            winner_name, leaderboard_records, all_matches, card_type="POTM"
        )
        card_file: Optional[discord.File] = None
        if potm_card:
            try:
                card_buf = render_fc27_card(potm_card)
                card_filename = f"POTM_{_file_slug(winner_name)}.png"
                card_file = discord.File(card_buf, filename=card_filename)
                pages[0].set_image(url=f"attachment://{card_filename}")
            except Exception as card_err:
                LOGGER.warning("Could not render POTM card: %s", card_err)

        send_kw: Dict[str, object] = {"embed": pages[0]}
        if card_file:
            send_kw["file"] = card_file
        if len(pages) > 1:
            send_kw["view"] = EmbedPaginationView(pages, author_id=interaction.user.id, custom_prefix="potm")
        await interaction.followup.send(**send_kw)

    # 8. /best-team
    @tree.command(
        name="best-team",
        description="Show teammates ranked by most co-op wins played together.",
    )
    async def best_team(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        all_matches = await excel_manager.get_all_matches()
        teams = calculate_best_teams(all_matches)
        winning_teams = [t for t in teams if t["wins"] > 0]

        if not winning_teams:
            await interaction.followup.send(
                "📋 No co-op teammate wins have been recorded yet.",
            )
            return

        top = winning_teams[0]
        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for rank, t in enumerate(teams, start=1):
            badge = medals[rank - 1] if rank <= 3 else f"**#{rank}**"
            win_word = "win" if t["wins"] == 1 else "wins"
            lines.append(
                f"{badge} **{t['team_name']}** — **{t['wins']}** {win_word} "
                f"({t['wins']}W / {t['losses']}L · {t['win_rate']:.1f}% WR · {t['goals']}G)"
            )

        header = (
            f"🏆 **{top['team_name']}** lead with **{top['wins']}** "
            f"{'win' if top['wins'] == 1 else 'wins'} together "
            f"({top['wins']}W / {top['losses']}L · {top['win_rate']:.1f}% WR)"
        )
        pages = build_paginated_embeds_from_lines(
            lines=lines,
            title="🤝 Best Co-op Teams — Most Wins Together",
            color=discord.Color.green(),
            page_size=5,
            header_desc=header,
            footer_prefix=f"Total teammate pairings: {len(teams)} • Sorted by wins together",
        )
        if len(pages) > 1:
            view = EmbedPaginationView(pages, author_id=interaction.user.id, custom_prefix="best_team")
            await interaction.followup.send(embed=pages[0], view=view)
        else:
            await interaction.followup.send(embed=pages[0])

    # 8b. /best-team-leader
    @tree.command(
        name="best-team-leader",
        description="View the Captains & Team Leaders leaderboard ranked by most wins as a leader.",
    )
    async def best_team_leader(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        all_matches = await excel_manager.get_all_matches()
        leaders = calculate_team_leader_aggregates(all_matches)

        embed = discord.Embed(
            title="👑 Captains & Team Leaders Leaderboard",
            description="Rankings based on wins when leading a team (first name in lineup).\n",
            color=discord.Color.gold(),
            timestamp=datetime.now(),
        )

        winning_leaders = [l for l in leaders if l["wins"] > 0]

        if not leaders:
            embed.description += (
                "\n📋 *No team leader data recorded yet.*\n\n"
                "To track team leaders, enter lineups with player names separated by '&' or ',' "
                "when submitting matches (e.g. `Skan & Jonny & Suri`). "
                "The **first player name** in each team is automatically designated as the leader!"
            )
            embed.set_footer(text="eFootball Co-op Captains • /best-team-leader")
            await interaction.followup.send(embed=embed)
            return

        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for idx, ldr in enumerate(leaders, start=1):
            rank_str = medals[idx - 1] if idx <= 3 else f"`#{idx}`"
            win_word = "Win" if ldr["wins"] == 1 else "Wins"
            match_word = "match" if ldr["matches_led"] == 1 else "matches"
            lines.append(
                f"{rank_str} **{ldr['player']}**: 👑 **{ldr['wins']} {win_word}** "
                f"• {ldr['matches_led']} {match_word} led "
                f"({ldr['win_rate']:.1f}% WR) — {ldr['losses']}L, {ldr['draws']}D"
            )

        pages = build_paginated_embeds_from_lines(
            lines=lines,
            title="👑 Captains & Team Leaders Leaderboard",
            color=discord.Color.gold(),
            page_size=5,
            header_desc="Rankings based on wins when leading a team (first name in lineup).",
            footer_prefix=f"Showing {len(leaders)} leaders • Leader = 1st player in team lineup",
            separator="\n",
        )
        if winning_leaders:
            top_leader = winning_leaders[0]
            for page_emb in pages:
                page_emb.add_field(
                    name="⭐ Most Successful Captain",
                    value=(
                        f"👑 **{top_leader['player']}** leads the lobby with **{top_leader['wins']} wins** "
                        f"across {top_leader['matches_led']} matches led ({top_leader['win_rate']:.1f}% WR)!"
                    ),
                    inline=False,
                )

        if len(pages) > 1:
            view = EmbedPaginationView(pages, author_id=interaction.user.id, custom_prefix="best_leader")
            await interaction.followup.send(embed=pages[0], view=view)
        else:
            await interaction.followup.send(embed=pages[0])

    # 8c. /captain-h2h
    @tree.command(
        name="captain-h2h",
        description="View head-to-head managerial rivalry stats between two team captains.",
    )
    @app_commands.describe(
        captain1="Select first team captain",
        captain2="Select second team captain",
    )
    @app_commands.autocomplete(captain1=player_autocomplete, captain2=player_autocomplete)
    async def captain_h2h(interaction: discord.Interaction, captain1: str, captain2: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        all_matches = await excel_manager.get_all_matches()
        try:
            data = calculate_captain_head_to_head(captain1, captain2, all_matches)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        c1 = data["captain1"]
        c2 = data["captain2"]

        if data["matches"] == 0:
            await interaction.response.send_message(
                f"📋 **{c1}** and **{c2}** have not faced each other as opposing team captains yet.",
            )
            return

        embed = discord.Embed(
            title=f"👑 Captain Head-to-Head — {c1} vs {c2}",
            color=discord.Color.gold(),
            timestamp=datetime.now(),
        )

        match_word = "match" if data["matches"] == 1 else "matches"
        embed.description = (
            f"⚔️ **Matches as Opposing Captains:** {data['matches']} {match_word}\n\n"
            f"🏆 **Record:** **{c1}** {data['c1_wins']}W — {data['draws']}D — {data['c2_wins']}W **{c2}**\n\n"
            f"⚽ **Team Goals:** {c1} ({data['c1_goals']}) — ({data['c2_goals']}) {c2}"
        )

        embed.add_field(
            name=f"⭐ Captain {c1}",
            value=(
                f"👑 **{data['c1_wins']} Wins** ({data['c1_win_rate']:.1f}% WR)\n"
                f"⚽ **{data['c1_goals']} Goals Scored** by led teams"
            ),
            inline=True,
        )
        embed.add_field(
            name=f"⭐ Captain {c2}",
            value=(
                f"👑 **{data['c2_wins']} Wins** ({data['c2_win_rate']:.1f}% WR)\n"
                f"⚽ **{data['c2_goals']} Goals Scored** by led teams"
            ),
            inline=True,
        )

        if data["clashes"]:
            recent_lines = []
            for item in reversed(data["clashes"][-5:]):
                score_str = format_match_scoreline(item["match"])
                winner_str = f"👑 {item['winner']} Win" if item['winner'] != "Draw" else "⚪ Draw"
                recent_lines.append(f"• `{item['match_id']}`: {score_str} ({winner_str})")
            embed.add_field(
                name="📜 Recent Clashes (Latest first)",
                value="\n".join(recent_lines),
                inline=False,
            )

        embed.set_footer(text=f"Total Captain Duels: {data['matches']} • Leader = 1st player in team lineup")
        await interaction.response.send_message(embed=embed)

    # 10. /fair-teams
    @tree.command(
        name="fair-teams",
        description="Split 4, 5, or 6 players into the fairest possible co-op teams.",
    )
    @app_commands.describe(
        player_count="Choose how many players are playing (4, 5, or 6)",
        players="Optional: enter names right here (comma separated), or leave blank for popup",
    )
    @app_commands.choices(
        player_count=[
            app_commands.Choice(name="4 players (2v2)", value=4),
            app_commands.Choice(name="5 players (3v2)", value=5),
            app_commands.Choice(name="6 players (3v3)", value=6),
        ]
    )
    async def fair_teams(
        interaction: discord.Interaction,
        player_count: app_commands.Choice[int],
        players: Optional[str] = None,
    ) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        expected_count = int(player_count.value if hasattr(player_count, "value") else player_count)
        if not players or not players.strip():
            await interaction.response.send_modal(
                FairTeamsModal(expected_count=expected_count, excel_manager=excel_manager)
            )
            return

        raw_names = parse_fair_team_names(players)
        if len(raw_names) != expected_count:
            await interaction.response.send_message(
                f"❌ You selected **{expected_count}** players, but entered **{len(raw_names)}**. Please enter exactly {expected_count} player names.",
                ephemeral=True,
            )
            return

        records = await excel_manager.get_leaderboard_from_sheet()
        all_matches = await excel_manager.get_all_matches()
        try:
            split = generate_fair_teams(raw_names, records, matches=all_matches)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        embed = build_fair_teams_embed(split, expected_count)
        await interaction.response.send_message(embed=embed)

    # 11. /form
    @tree.command(
        name="form",
        description="Show a player's recent 5-match form, streaks, and recent match performances.",
    )
    @app_commands.describe(player="Select player from list")
    @app_commands.autocomplete(player=player_autocomplete)
    async def form(interaction: discord.Interaction, player: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        all_matches = await excel_manager.get_all_matches()
        form_data = calculate_player_form(player, all_matches, window=5)

        if form_data["total_matches"] == 0:
            await interaction.followup.send(
                f"📋 No match appearances recorded yet for **{form_data['player']}**.",
            )
            return

        badge_map = {"W": "🟢 W", "L": "🔴 L", "D": "⚪ D"}
        form_display = "  ·  ".join(badge_map[o] for o in form_data["form_list"])

        streak_type = form_data["current_streak_type"]
        streak_cnt = form_data["current_streak_count"]
        streak_word = {"W": "Win", "L": "Loss", "D": "Draw"}.get(streak_type, "")
        streak_str = f"{streak_cnt} {streak_word} Streak" if streak_cnt else "None"

        recent_lines = []
        for idx, item in enumerate(form_data["recent"], start=1):
            res_badge = badge_map[item["outcome"]]
            score_line = format_match_scoreline(item["match"])
            recent_lines.append(
                f"{idx}. {res_badge} — {score_line} ({item['goals']}G, {item['assists']}A)"
            )

        embed = discord.Embed(
            title=f"📈 Recent Form — {form_data['player']}",
            description=(
                f"**Last {len(form_data['recent'])} (Latest first):** {form_display}\n\n"
                f"**Current Streak:** {streak_str} · **Best Win Streak:** {form_data['longest_win_streak']} · **Unbeaten Streak:** {form_data['longest_unbeaten_streak']}\n\n"
                + "\n\n".join(recent_lines)
            ),
            color=discord.Color.blue(),
            timestamp=datetime.now(),
        )
        chart_buf = render_form_chart(form_data["player"], form_data["history"])
        slug = re.sub(r"[^a-zA-Z0-9_-]", "", form_data["player"].lower()) or "player"
        chart_name = f"{slug}_form_chart.png"
        chart_file = discord.File(fp=chart_buf, filename=chart_name)
        embed.set_image(url=f"attachment://{chart_name}")
        embed.set_footer(text=f"Total matches played: {form_data['total_matches']}")
        await interaction.followup.send(embed=embed, file=chart_file)

    # 12. /h2h
    @tree.command(
        name="h2h",
        description="View head-to-head rivalry and duo chemistry stats between two players.",
    )
    @app_commands.describe(
        player1="Select first player",
        player2="Select second player",
    )
    @app_commands.autocomplete(player1=player_autocomplete, player2=player_autocomplete)
    async def h2h(interaction: discord.Interaction, player1: str, player2: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        all_matches = await excel_manager.get_all_matches()
        try:
            h2h_data = calculate_head_to_head(player1, player2, all_matches)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        p1 = h2h_data["player1"]
        p2 = h2h_data["player2"]
        tog = h2h_data["together"]
        aga = h2h_data["against"]

        if tog["matches"] == 0 and aga["matches"] == 0:
            await interaction.response.send_message(
                f"📋 **{p1}** and **{p2}** have not shared any recorded matches yet.",
            )
            return

        embed = discord.Embed(
            title=f"⚔️ Head-to-Head & Chemistry — {p1} vs {p2}",
            color=discord.Color.magenta(),
            timestamp=datetime.now(),
        )

        if tog["matches"] > 0:
            tog_val = (
                f"**Matches Together:** {tog['matches']}\n\n"
                f"**Record:** {tog['wins']}W / {tog['losses']}L ({tog['win_rate']:.1f}% WR)\n\n"
                f"**{p1}:** {tog['p1_goals']}G, {tog['p1_assists']}A · "
                f"**{p2}:** {tog['p2_goals']}G, {tog['p2_assists']}A"
            )
        else:
            tog_val = "No matches played on the same team yet."

        if aga["matches"] > 0:
            aga_val = (
                f"**Matches Against:** {aga['matches']}\n\n"
                f"**Wins:** {p1} {aga['p1_wins']} — {aga['p2_wins']} {p2}\n\n"
                f"**{p1}:** {aga['p1_goals']}G, {aga['p1_assists']}A ({aga['p1_win_rate']:.1f}% WR)\n\n"
                f"**{p2}:** {aga['p2_goals']}G, {aga['p2_assists']}A ({aga['p2_win_rate']:.1f}% WR)"
            )
        else:
            aga_val = "No matches played on opposing teams yet."

        embed.add_field(name="🤝 Playing Together", value=tog_val, inline=False)
        embed.add_field(name="🥊 Playing Against Each Other", value=aga_val, inline=False)
        embed.set_footer(text=f"Total shared matches: {tog['matches'] + aga['matches']}")
        await interaction.response.send_message(embed=embed)

    # 13. /compare
    @tree.command(
        name="compare",
        description="Side-by-side career statistics comparison of two players.",
    )
    @app_commands.describe(
        player1="Select first player",
        player2="Select second player",
    )
    @app_commands.autocomplete(player1=player_autocomplete, player2=player_autocomplete)
    async def compare(interaction: discord.Interaction, player1: str, player2: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        records = await excel_manager.get_leaderboard_from_sheet()
        c1 = canonicalize_player_name(player1)
        c2 = canonicalize_player_name(player2)
        if c1.lower() == c2.lower():
            await interaction.response.send_message(
                f"❌ Please select two different players to compare (both resolved to **{c1}**).",
                ephemeral=True,
            )
            return

        r1 = next((r for r in records if r["player"].lower() == c1.lower()), None)
        r2 = next((r for r in records if r["player"].lower() == c2.lower()), None)
        if not r1 or not r2:
            missing = c1 if not r1 else c2
            await interaction.response.send_message(
                f"❌ Player **{missing}** was not found in Excel leaderboard. Use `/teammates` to see registered players.",
                ephemeral=True,
            )
            return

        rating1 = compute_player_card_ovr(r1)
        rating2 = compute_player_card_ovr(r2)

        def _cmp_line(label: str, v1: float | int, v2: float | int, fmt: str = "d") -> str:
            s1 = f"{v1:{fmt}}"
            s2 = f"{v2:{fmt}}"
            if v1 > v2:
                return f"**{label}:** ◀️ **{s1}**  vs  {s2}"
            if v2 > v1:
                return f"**{label}:** {s1}  vs  **{s2}** ▶️"
            return f"**{label}:** {s1}  vs  {s2}"

        rows = [
            _cmp_line("Matches Played", r1["matches_played"], r2["matches_played"]),
            _cmp_line("Goals", r1["goals"], r2["goals"]),
            _cmp_line("Assists", r1["assists"], r2["assists"]),
            _cmp_line("G/A", r1["ga"], r2["ga"]),
            _cmp_line("Wins", r1["wins"], r2["wins"]),
            _cmp_line("Win Rate%", r1["win_rate"], r2["win_rate"], ".1f"),
            _cmp_line("GPG", r1["gpg"], r2["gpg"], ".2f"),
            _cmp_line("APG", r1["apg"], r2["apg"], ".2f"),
            _cmp_line("GAPG", r1["gapg"], r2["gapg"], ".2f"),
            _cmp_line("Hattricks", r1.get("hattricks", 0), r2.get("hattricks", 0)),
            _cmp_line("Card OVR", rating1, rating2, "d"),
        ]

        embed = discord.Embed(
            title=f"⚖️ Player Comparison — {r1['player']} vs {r2['player']}",
            description="\n\n".join(rows),
            color=discord.Color.teal(),
            timestamp=datetime.now(),
        )
        chart_buf = render_compare_chart(r1, rating1, r2, rating2)
        chart_name = "player_compare_chart.png"
        chart_file = discord.File(fp=chart_buf, filename=chart_name)
        embed.set_image(url=f"attachment://{chart_name}")
        embed.set_footer(text="◀️ / ▶️ highlights the leader in each stat • Fetched from Excel")
        await interaction.response.send_message(embed=embed, file=chart_file)

    # 14. /hall-of-fame
    @tree.command(
        name="hall-of-fame",
        description="View all-time club records, biggest wins, single-match highs, and milestones.",
    )
    async def hall_of_fame(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        all_matches = await excel_manager.get_all_matches()
        hof = calculate_hall_of_fame(all_matches)
        if not hof:
            await interaction.followup.send(
                "📋 No matches recorded yet. Once matches are saved, the Hall of Fame will appear here!",
            )
            return

        embed = build_hall_of_fame_embed(hof)
        await interaction.followup.send(embed=embed)

    # 15. /card
    @tree.command(
        name="card",
        description="Generate an FC 27-style Ultimate Team player card image from career stats.",
    )
    @app_commands.describe(player="Select player from list")
    @app_commands.autocomplete(player=player_autocomplete)
    async def card(interaction: discord.Interaction, player: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        records = await excel_manager.get_leaderboard_from_sheet()
        all_matches = await excel_manager.get_all_matches()
        card_stats = calculate_player_card_stats(player, records, all_matches)

        if not card_stats:
            await interaction.followup.send(
                f"❌ Player **{player}** was not found in Excel leaderboard. Use `/teammates` to see registered players.",
            )
            return

        png_buf = render_fc27_card(card_stats)
        safe_slug = re.sub(r"[^a-zA-Z0-9_-]", "", card_stats["player"].lower()) or "player"
        filename = f"{safe_slug}_fc27_card.png"
        file = discord.File(fp=png_buf, filename=filename)

        if card_stats.get("position") == "GK":
            stats_desc = (
                f"**DIV:** {card_stats.get('div', 99)} · **HAN:** {card_stats.get('han', 99)} · **KIC:** {card_stats.get('kic', 99)} · "
                f"**REF:** {card_stats.get('ref', 99)} · **SPE:** {card_stats.get('spe', 99)} · **POS:** {card_stats.get('pos', 99)}"
            )
            card_title = f"👑 Special Tribute GK Card — {card_stats['player']} ({card_stats['rating']} OVR)" if card_stats.get("is_tribute") else f"🃏 FC 27 Goalkeeper Card — {card_stats['player']} ({card_stats['rating']} OVR)"
            footer_text = "Legendary 99 OVR Special Tribute Card • Permanent Hall of Fame Status" if card_stats.get("is_tribute") else "FC 27 Goalkeeper Attributes: DIV · HAN · KIC · REF · SPE · POS"
        else:
            stats_desc = (
                f"**PAC:** {card_stats['pace']} · **SHO:** {card_stats['shooting']} · **PAS:** {card_stats['passing']} · "
                f"**DRI:** {card_stats['dribbling']} · **DEF:** {card_stats['defending']} · **PHY:** {card_stats['physical']}"
            )
            card_title = f"🃏 FC 27 Player Card — {card_stats['player']} ({card_stats['rating']} OVR)"
            footer_text = "OVR=60–99 · PAC=71–99 · SHO=Goals · PAS=Assists · DRI=GAPG · DEF=Wins/GC/CS · PHY=Avg(OVR,PAC,DRI)"

        embed = discord.Embed(
            title=card_title,
            description=stats_desc,
            color=discord.Color.gold(),
            timestamp=datetime.now(),
        )
        embed.set_image(url=f"attachment://{filename}")
        embed.set_footer(text=footer_text)
        await interaction.followup.send(embed=embed, file=file)

    # 16. /chemistry
    @tree.command(
        name="chemistry",
        description="View a player's best partner, cursed duo, kryptonite, and favorite opponent.",
    )
    @app_commands.describe(player="Select player from list")
    @app_commands.autocomplete(player=player_autocomplete)
    async def chemistry(interaction: discord.Interaction, player: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        all_matches = await excel_manager.get_all_matches()
        try:
            chem = calculate_player_chemistry(player, all_matches)
        except ValueError as exc:
            await interaction.followup.send(f"❌ {exc}")
            return

        if chem["total_matches"] == 0:
            await interaction.followup.send(
                f"📋 No match appearances recorded yet for **{chem['player']}**.",
            )
            return

        sections = []
        if chem["best_partner"]:
            bp = chem["best_partner"]
            sections.append(
                f"💚 **Best Partner:** **{bp['player']}** — {bp['wins']}W / {bp['losses']}L ({bp['win_rate']:.1f}% WR in {bp['matches']} matches)"
            )
        if chem["cursed_duo"]:
            cd = chem["cursed_duo"]
            sections.append(
                f"💀 **Cursed Duo:** **{cd['player']}** — {cd['wins']}W / {cd['losses']}L ({cd['win_rate']:.1f}% WR in {cd['matches']} matches)"
            )
        if chem["most_frequent_partner"]:
            fp = chem["most_frequent_partner"]
            sections.append(
                f"🤝 **Most Frequent Teammate:** **{fp['player']}** — {fp['matches']} matches together ({fp['win_rate']:.1f}% WR)"
            )
        if chem["favorite_victim"]:
            fv = chem["favorite_victim"]
            sections.append(
                f"🎯 **Favorite Victim:** **{fv['player']}** — {fv['my_wins']}W / {fv['opp_wins']}L against them ({fv['my_win_rate']:.1f}% WR)"
            )
        if chem["kryptonite"]:
            kr = chem["kryptonite"]
            sections.append(
                f"🧲 **Kryptonite:** **{kr['player']}** — lost {kr['opp_wins']} of {kr['matches']} against them ({kr['opp_win_rate']:.1f}% opponent WR)"
            )

        embed = discord.Embed(
            title=f"🧪 Synergy & Rivalry Matrix — {chem['player']}",
            description="\n\n".join(sections) if sections else "Not enough teammate/opponent data yet.",
            color=discord.Color.purple(),
            timestamp=datetime.now(),
        )
        embed.set_footer(text=f"Computed across {chem['total_matches']} matches played • Prefers 2+ match sample when available")
        await interaction.followup.send(embed=embed)

    async def match_id_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> List[app_commands.Choice[str]]:
        """Dropdown list of recent matches showing players and score for easy selection."""
        query = current.strip().lower()
        try:
            all_matches = await excel_manager.get_all_matches()
        except Exception:
            return []

        choices: List[app_commands.Choice[str]] = []
        for m in reversed(all_matches):
            plain_score = format_match_scoreline(m).replace("**", "")
            label = f"{m.match_id} — {plain_score}"
            if len(label) > 100:
                label = label[:97] + "..."
            if not query or query in label.lower():
                choices.append(app_commands.Choice(name=label, value=m.match_id))
            if len(choices) >= 25:
                break
        return choices

    # 17. /edit-match
    @tree.command(
        name="edit-match",
        description="Edit a saved match's players, goals, assists, scores, or result.",
    )
    @app_commands.describe(match_id="Select the match to edit")
    @app_commands.autocomplete(match_id=match_id_autocomplete)
    async def edit_match(interaction: discord.Interaction, match_id: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        if not is_user_admin(interaction, config):
            await interaction.response.send_message(
                "❌ Only server administrators can edit match records.",
                ephemeral=True,
            )
            return

        match_rec = await excel_manager.get_match(match_id.strip())
        if not match_rec:
            await interaction.response.send_message(
                f"❌ Match **{match_id}** was not found.",
                ephemeral=True,
            )
            return

        modal = EditSavedMatchModal(match_record=match_rec, excel_manager=excel_manager)
        await interaction.response.send_modal(modal)

    # 18. /leaders
    @tree.command(
        name="leaders",
        description="View the #1 leader(s) for each stat category at a glance.",
    )
    async def leaders(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        records = await excel_manager.get_leaderboard_from_sheet()
        if not records:
            await interaction.followup.send(
                "📋 No match statistics have been recorded yet in Excel. Use `/add-match-image` or `/add-match-text` to record a match!",
            )
            return

        categories = [
            ("⚽", "Goals", "goals", "d"),
            ("🅰️", "Assists", "assists", "d"),
            ("🔥", "G/A", "ga", "d"),
            ("🎯", "GPG", "gpg", ".2f"),
            ("🎁", "APG", "apg", ".2f"),
            ("⚡", "GAPG", "gapg", ".2f"),
            ("🏆", "Wins", "wins", "d"),
            ("📈", "Win Rate", "win_rate", ".1f%"),
            ("🎩", "Hattricks", "hattricks", "d"),
            ("🧤", "Clean Sheets", "clean_sheets", "d"),
        ]

        lines: List[str] = []
        for emoji, label, key, fmt in categories:
            top_val = max(r.get(key, 0) for r in records)
            if top_val <= 0:
                lines.append(f"{emoji} **{label}:** None yet")
                continue

            holders = [r["player"] for r in records if r.get(key, 0) == top_val]
            holders_str = ", ".join(holders)
            if fmt == ".1f%":
                val_str = f"{float(top_val):.1f}%"
            elif fmt == ".2f":
                val_str = f"{float(top_val):.2f}"
            else:
                val_str = str(int(top_val))

            lines.append(f"{emoji} **{label}:** **{holders_str}** — {val_str}")

        embed = discord.Embed(
            title="👑 Stat Leaders — Current #1s",
            description="\n\n".join(lines),
            color=discord.Color.gold(),
            timestamp=datetime.now(),
        )
        embed.set_footer(text=f"Across {len(records)} registered players • Fetched from Excel")
        await interaction.followup.send(embed=embed)

    # 19. /recap
    @tree.command(
        name="recap",
        description="View a session recap of today's matches, session MVP, and highlights.",
    )
    @app_commands.describe(date="Specific date in YYYY-MM-DD format (optional, defaults to latest session)")
    async def recap(interaction: discord.Interaction, date: Optional[str] = None) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        all_matches = await excel_manager.get_all_matches()
        summary = calculate_session_recap(all_matches, target_date=date)

        if summary["total_matches"] == 0:
            date_label = date or "the latest match day"
            await interaction.followup.send(f"📋 No matches found for **{date_label}**.")
            return

        embed = discord.Embed(
            title=f"📋 Matchday Session Recap — {summary['date']}",
            color=discord.Color.blue(),
            timestamp=datetime.now(),
        )

        overview_lines = [
            f"**Matches Played:** {summary['total_matches']}",
            f"**Total Goals Scored:** {summary['total_goals']}",
            f"**Clean Sheet Victories:** {summary['clean_sheets']}",
        ]
        if summary["biggest_win_match"]:
            bw = summary["biggest_win_match"]
            overview_lines.append(f"**Biggest Blowout (+{summary['biggest_win_margin']} goals):** {format_match_scoreline(bw)}")

        embed.add_field(name="📊 Session Overview", value="\n".join(overview_lines), inline=False)

        mvp = summary.get("mvp")
        if mvp:
            embed.add_field(
                name="⭐ Session MVP",
                value=f"👑 **{mvp['player']}** — {mvp['goals']}G, {mvp['assists']}A ({mvp['wins']}W - {mvp['losses']}L • Impact: {mvp['score']})",
                inline=False,
            )

        leader_bits = []
        if summary.get("top_scorer") and summary["top_scorer"]["goals"] > 0:
            ts = summary["top_scorer"]
            leader_bits.append(f"⚽ **Top Scorer:** {ts['player']} ({ts['goals']}G)")
        if summary.get("top_playmaker") and summary["top_playmaker"]["assists"] > 0:
            tp = summary["top_playmaker"]
            leader_bits.append(f"🎯 **Playmaker:** {tp['player']} ({tp['assists']}A)")
        if leader_bits:
            embed.add_field(name="🔥 Top Performers", value="\n".join(leader_bits), inline=False)

        match_lines = [f"{idx}. {format_match_scoreline(m)}" for idx, m in enumerate(reversed(summary["matches"][-8:]), start=1)]
        embed.add_field(name="📜 Match Results (Latest first)", value="\n\n".join(match_lines), inline=False)
        embed.set_footer(text=f"Total session matches: {summary['total_matches']} • Use /recap date:YYYY-MM-DD for past sessions")
        await interaction.followup.send(embed=embed)

    # 20. /trophies
    @tree.command(
        name="trophies",
        description="View unlockable career achievements, badges, and milestones for a player.",
    )
    @app_commands.describe(player="Select player from list")
    @app_commands.autocomplete(player=player_autocomplete)
    async def trophies(interaction: discord.Interaction, player: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        all_matches = await excel_manager.get_all_matches()
        all_stats = await excel_manager.get_all_player_stats()
        aggs = calculate_player_aggregates(all_stats, matches=all_matches)
        t_data = calculate_player_trophies(player, all_matches, aggs)

        embed = discord.Embed(
            title=f"🏆 Trophy Room & Badges — {t_data['player']}",
            description=f"Unlocked **{t_data['total_unlocked']} of {t_data['total_badges']}** Achievements",
            color=discord.Color.gold(),
            timestamp=datetime.now(),
        )

        if t_data["unlocked"]:
            unlocked_lines = [
                f"{emoji} **{name}** — *{desc}*"
                for emoji, name, desc, _ in t_data["unlocked"]
            ]
            embed.add_field(name="✨ Unlocked Achievements", value="\n\n".join(unlocked_lines), inline=False)

        if t_data["locked"]:
            locked_lines = [
                f"🔒 **{name}** — *{desc}*"
                for _, name, desc, _ in t_data["locked"]
            ]
            embed.add_field(name="⏳ In Progress / Locked", value="\n\n".join(locked_lines), inline=False)

        embed.set_footer(text="Earn badges dynamically by playing matches and setting club records!")
        await interaction.followup.send(embed=embed)

    # 21. /tierlist
    @tree.command(
        name="tierlist",
        description="Display an S/A/B/C visual tier list ranking all server players.",
    )
    async def tierlist(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer()

        records = await excel_manager.get_leaderboard_from_sheet()
        all_matches = await excel_manager.get_all_matches()
        if not records:
            await interaction.followup.send("📋 No player records found to generate a tier list.")
            return

        tiers = calculate_player_tierlist(records, all_matches)
        chart_buf = render_tierlist_card(tiers)
        chart_file = discord.File(fp=chart_buf, filename="server_tierlist.png")

        s_names = ", ".join(f"{p['player']} ({p['ovr']})" for p in tiers["S"]) or "None"
        a_names = ", ".join(f"{p['player']} ({p['ovr']})" for p in tiers["A"]) or "None"
        b_names = ", ".join(f"{p['player']} ({p['ovr']})" for p in tiers["B"]) or "None"
        c_names = ", ".join(f"{p['player']} ({p['ovr']})" for p in tiers["C"]) or "None"

        embed = discord.Embed(
            title="🏅 Co-op Squad Tier List",
            description=(
                f"🔴 **S Tier (88+ OVR):** {s_names}\n\n"
                f"🟠 **A Tier (78-87 OVR):** {a_names}\n\n"
                f"🔵 **B Tier (70-77 OVR):** {b_names}\n\n"
                f"⚪ **C Tier (<70 OVR):** {c_names}"
            ),
            color=discord.Color.dark_purple(),
            timestamp=datetime.now(),
        )
        embed.set_image(url="attachment://server_tierlist.png")
        embed.set_footer(text="Rankings calibrated by FC 27 OVR ratings and career statistics")
        await interaction.followup.send(embed=embed, file=chart_file)

    @tree.command(
        name="squad",
        description="Display the starting lineup and tactical pitch view of the co-op squad",
    )
    async def squad(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer(thinking=True)
        records = await excel_manager.get_leaderboard_from_sheet()
        all_matches = await excel_manager.get_all_matches()
        if not records:
            await interaction.followup.send("📋 No player records found to generate a squad lineup.")
            return

        lineup = calculate_squad_lineup(records, all_matches)
        pitch_buf = render_squad_pitch(lineup, title="CO-OP STARTING XI & SQUAD PITCH")
        pitch_file = discord.File(fp=pitch_buf, filename="squad_pitch.png")

        gk_str = ", ".join(f"**{p['player']}** ({p['rating']})" for p in lineup.get("goalkeepers", []))
        att_str = ", ".join(f"**{p['player']}** ({p['rating']})" for p in lineup["attackers"]) or "None"
        mid_str = ", ".join(f"**{p['player']}** ({p['rating']})" for p in lineup["midfielders"]) or "None"
        def_str = ", ".join(f"**{p['player']}** ({p['rating']})" for p in lineup["defenders"]) or "None"

        desc = f"**Average OVR:** ⭐ **{lineup['avg_ovr']}** • **Squad Size:** {lineup['squad_size']} Players\n\n"
        if gk_str:
            desc += f"🧤 **Goalkeeper:** {gk_str}\n"
        desc += (
            f"⚔️ **Attackers:** {att_str}\n"
            f"🎯 **Midfielders:** {mid_str}\n"
            f"🛡️ **Defenders:** {def_str}"
        )

        embed = discord.Embed(
            title="⚽ Co-op Squad Starting Lineup",
            description=desc,
            color=discord.Color.brand_green(),
            timestamp=datetime.now(),
        )
        embed.set_image(url="attachment://squad_pitch.png")
        embed.set_footer(text="Tactical pitch lineup based on FC 27 OVR ratings and position profiling")
        await interaction.followup.send(embed=embed, file=pitch_file)

    @tree.command(
        name="totw",
        description="Display the Team of the Week tactical pitch lineup",
    )
    async def totw(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer(thinking=True)
        records = await excel_manager.get_leaderboard_from_sheet()
        all_matches = await excel_manager.get_all_matches()
        if not records:
            await interaction.followup.send("📋 No player records found to generate Team of the Week.")
            return

        lineup = calculate_squad_lineup(records, all_matches)
        pitch_buf = render_squad_pitch(lineup, title="CO-OP TEAM OF THE WEEK (TOTW)")
        pitch_file = discord.File(fp=pitch_buf, filename="totw_pitch.png")

        gk_str = ", ".join(f"**{p['player']}** ({p['rating']})" for p in lineup.get("goalkeepers", []))
        att_str = ", ".join(f"**{p['player']}** ({p['rating']})" for p in lineup["attackers"]) or "None"
        mid_str = ", ".join(f"**{p['player']}** ({p['rating']})" for p in lineup["midfielders"]) or "None"
        def_str = ", ".join(f"**{p['player']}** ({p['rating']})" for p in lineup["defenders"]) or "None"

        desc = f"**Squad Average OVR:** ⭐ **{lineup['avg_ovr']}** • **4-3-3 Attack Formation**\n\n"
        if gk_str:
            desc += f"🧤 **Goalkeeper:** {gk_str}\n"
        desc += (
            f"🛡️ **Defenders:** {def_str}\n"
            f"🎯 **Midfielders:** {mid_str}\n"
            f"⚔️ **Attackers:** {att_str}"
        )

        embed = discord.Embed(
            title="🌟 Co-op Team of the Week (TOTW)",
            description=desc,
            color=discord.Color.gold(),
            timestamp=datetime.now(),
        )
        embed.set_image(url="attachment://totw_pitch.png")
        embed.set_footer(text="EA FC 27 Team of the Week • Starting Tactical Formation")
        await interaction.followup.send(embed=embed, file=pitch_file)

    @tree.command(
        name="duo-card",
        description="Display an EA FC Dynamic Duo dual card showcasing chemistry, synergy, and partnership stats",
    )
    @app_commands.describe(
        player1="Name of the first partner",
        player2="Name of the second partner",
    )
    async def duo_card(interaction: discord.Interaction, player1: str, player2: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer(thinking=True)
        records = await excel_manager.get_leaderboard_from_sheet()
        all_matches = await excel_manager.get_all_matches()

        try:
            duo_data = calculate_duo_card_stats(player1, player2, records, all_matches)
        except ValueError as e:
            await interaction.followup.send(f"⚠️ {e}")
            return
        except Exception as e:
            LOGGER.exception("Failed to calculate duo card stats")
            await interaction.followup.send(f"⚠️ An error occurred while generating the duo card: {e}")
            return

        chart_buf = render_duo_card(duo_data)
        chart_file = discord.File(fp=chart_buf, filename="dynamic_duo.png")

        c1 = duo_data["card1"]
        c2 = duo_data["card2"]

        embed = discord.Embed(
            title=f"✨ Dynamic Duo: {duo_data['player1']} & {duo_data['player2']}",
            description=(
                f"**{duo_data['title']}** ({duo_data['synergy_tier']} Chemistry)\n\n"
                f"🤝 **Matches as Duo:** {duo_data['matches_together']}\n"
                f"🏆 **Win Rate Together:** **{duo_data['win_rate']:.1f}%** ({duo_data['wins_together']}W - {duo_data['draws_together']}D - {duo_data['losses_together']}L)\n"
                f"⚽ **Combined G/A:** **{duo_data['combined_ga']}** ({duo_data['combined_goals']} Goals, {duo_data['combined_assists']} Assists)\n"
                f"🧤 **Clean Sheets:** {duo_data['clean_sheets_together']}\n"
                f"⭐ **Duo Average OVR:** **{duo_data['avg_ovr']}** ({c1['player']} {c1['rating']} | {c2['player']} {c2['rating']})"
            ),
            color=discord.Color.from_rgb(*duo_data["synergy_color"]),
            timestamp=datetime.now(),
        )
        embed.set_image(url="attachment://dynamic_duo.png")
        embed.set_footer(text="EA FC 27 Dynamic Duo • Special Partnership Chemistry Card")
        await interaction.followup.send(embed=embed, file=chart_file)

    @tree.command(
        name="rivalry",
        description="Head-to-head grudge match tracker when two players clashed on opposing teams",
    )
    @app_commands.describe(
        player1="Name of the first player",
        player2="Name of the rival player",
    )
    async def rivalry(interaction: discord.Interaction, player1: str, player2: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        await interaction.response.defer(thinking=True)
        all_matches = await excel_manager.get_all_matches()

        try:
            riv = calculate_player_rivalry(player1, player2, all_matches)
        except ValueError as e:
            await interaction.followup.send(f"⚠️ {e}")
            return
        except Exception as e:
            LOGGER.exception("Failed to compute player rivalry")
            await interaction.followup.send(f"⚠️ An error occurred while computing rivalry: {e}")
            return

        if riv["total_clashes"] == 0:
            await interaction.followup.send(f"⚔️ **{riv['player1']}** and **{riv['player2']}** have never faced each other on opposing teams yet!")
            return

        p1 = riv["player1"]
        p2 = riv["player2"]

        recent_text = ""
        for c in riv["recent_clashes"]:
            winner_icon = "🟢" if c["winner"] == p1 else ("🔴" if c["winner"] == p2 else "⚪")
            recent_text += f"{winner_icon} **{c['date']}** • `{c['scoreline']}` (Winner: **{c['winner']}**)\n"

        embed = discord.Embed(
            title=f"⚔️ Head-to-Head Rivalry: {p1} vs {p2}",
            description=f"{riv['bragging_rights']}\n\n🔥 **Active Streak:** {riv['current_streak']}",
            color=discord.Color.dark_red() if riv["leader"] == p1 else (discord.Color.blue() if riv["leader"] == p2 else discord.Color.greyple()),
            timestamp=datetime.now(),
        )

        embed.add_field(
            name=f"📊 Head-to-Head Record ({riv['total_clashes']} Clashes)",
            value=(
                f"**{p1}:** {riv['p1_wins']} Wins ({riv['p1_win_rate']:.1f}%)\n"
                f"**{p2}:** {riv['p2_wins']} Wins ({riv['p2_win_rate']:.1f}%)\n"
                f"**Draws:** {riv['draws']}"
            ),
            inline=True,
        )

        embed.add_field(
            name="⚽ Goals & Assists in Clashes",
            value=(
                f"**{p1}:** {riv['p1_goals']}G / {riv['p1_assists']}A\n"
                f"**{p2}:** {riv['p2_goals']}G / {riv['p2_assists']}A\n"
                f"**Total Clash Goals:** {riv['p1_goals'] + riv['p2_goals']}"
            ),
            inline=True,
        )

        if riv["p1_biggest_win"] or riv["p2_biggest_win"]:
            biggest_win_str = (
                f"• **{p1} Biggest Win:** {riv['p1_biggest_win'] or 'None'}\n"
                f"• **{p2} Biggest Win:** {riv['p2_biggest_win'] or 'None'}"
            )
            embed.add_field(name="💥 Blowout Victories", value=biggest_win_str, inline=False)

        if recent_text:
            embed.add_field(name="🕒 Recent Encounters", value=recent_text, inline=False)

        embed.set_footer(text="Grudge Match Tracker • Co-op Historical Head-to-Head")
        await interaction.followup.send(embed=embed)

    @tree.command(
        name="predict",
        description="Predict the outcome and exact score of the upcoming match",
    )
    @app_commands.describe(
        outcome="Match outcome prediction (Home Win, Away Win, or Draw)",
        score="Optional exact scoreline prediction (e.g. '3-1', '2-2')",
    )
    @app_commands.choices(
        outcome=[
            app_commands.Choice(name="Home Win", value="Home Win"),
            app_commands.Choice(name="Away Win", value="Away Win"),
            app_commands.Choice(name="Draw", value="Draw"),
        ]
    )
    async def predict(
        interaction: discord.Interaction,
        outcome: app_commands.Choice[str],
        score: Optional[str] = None,
    ) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        user_id = interaction.user.id
        user_name = interaction.user.display_name

        kickoff = engagement.KickoffStore(excel_manager.workbook_path.parent).get()
        if not kickoff or engagement.kickoff_is_stale(kickoff):
            await interaction.response.send_message(
                "⏳ No match is open for predictions. Start one with `/kickoff`.", ephemeral=True
            )
            return
        if not engagement.kickoff_is_open(kickoff):
            locked_ts = int(engagement.kickoff_locks_at(kickoff).timestamp())
            await interaction.response.send_message(
                f"🔒 Predictions for **{engagement.kickoff_label(kickoff)}** closed <t:{locked_ts}:R>.", ephemeral=True
            )
            return

        if score and score.strip():
            clean_score = PREDICTIONS_MANAGER.normalize_score(score)
            if not clean_score:
                await interaction.response.send_message(
                    f"❌ I couldn't read the score '{score[:30]}'. Type it like `3-1`.", ephemeral=True
                )
                return
            home_goals, away_goals = (int(x) for x in clean_score.split("-"))
            # A level score with a winner is allowed: that's a penalty shootout
            if home_goals != away_goals and outcome.value != ("Home Win" if home_goals > away_goals else "Away Win"):
                await interaction.response.send_message(
                    f"❌ A score of {clean_score} doesn't fit **{outcome.value}**.", ephemeral=True
                )
                return

        try:
            entry = PREDICTIONS_MANAGER.set_prediction(
                user_id=user_id,
                user_name=user_name,
                outcome=outcome.value,
                score=score,
            )
        except Exception as e:
            LOGGER.exception("Failed to record prediction")
            await interaction.response.send_message(f"⚠️ Error saving prediction: {e}", ephemeral=True)
            return

        score_text = f" with score **{entry['score']}**" if entry["score"] else ""
        embed = discord.Embed(
            title="🎯 Prediction Locked In!",
            description=(
                f"**{user_name}** predicted **{entry['outcome']}**{score_text} for "
                f"**{engagement.kickoff_label(kickoff)}**!\n"
                f"Predictions close <t:{int(engagement.kickoff_locks_at(kickoff).timestamp())}:R>.\n\n"
                "**Scoring Rules:**\n"
                "• **+1 pt** for correct match outcome (Home / Away / Draw)\n"
                "• **+3 bonus pts** for exact scoreline (+4 pts total!)\n\n"
                "*Points will be awarded automatically once the match screenshot is saved.*"
            ),
            color=discord.Color.green(),
            timestamp=datetime.now(),
        )
        embed.set_footer(text="Use /predictions-leaderboard to check server standings")
        await interaction.response.send_message(embed=embed)

    @tree.command(
        name="predictions-leaderboard",
        description="View the server matchday predictions leaderboard and standing points",
    )
    async def predictions_leaderboard(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        standings = PREDICTIONS_MANAGER.get_leaderboard()
        pending = PREDICTIONS_MANAGER.get_all_pending()

        if not standings:
            embed = discord.Embed(
                title="🏆 Matchday Predictions Standings",
                description="No predictions have been scored yet! Use `/predict` to make your pick for the next match.",
                color=discord.Color.gold(),
                timestamp=datetime.now(),
            )
            pages = [embed]
        else:
            lines = []
            medals = ["🥇", "🥈", "🥉"]
            for idx, s in enumerate(standings, start=1):
                icon = medals[idx - 1] if idx <= 3 else f"`#{idx}`"
                lines.append(
                    f"{icon} **{s['user_name']}** — **{s['points']} pts** "
                    f"({s['correct_outcomes']} correct, {s['exact_scores']} exact / {s['total_predictions']} picks)"
                )
            pages = build_paginated_embeds_from_lines(
                lines=lines,
                title="🏆 Matchday Predictions Standings",
                color=discord.Color.gold(),
                page_size=5,
                footer_prefix="Scoring: +1 pt correct outcome, +3 bonus pts exact score",
                separator="\n",
            )

        if pending:
            p_lines = [
                f"• **{p['user_name']}**: {p['outcome']}" + (f" ({p['score']})" if p.get("score") else "")
                for p in pending
            ]
            for page_emb in pages:
                page_emb.add_field(
                    name=f"⏳ Pending Picks for Next Match ({len(pending)})",
                    value="\n".join(p_lines),
                    inline=False,
                )

        if not standings:
            pages[0].set_footer(text="Scoring: +1 pt correct outcome, +3 bonus pts exact score")

        if len(pages) > 1:
            view = EmbedPaginationView(pages, author_id=interaction.user.id, custom_prefix="pred_lb")
            await interaction.response.send_message(embed=pages[0], view=view)
        else:
            await interaction.response.send_message(embed=pages[0])

    # 17. /say (Speak as Bot)
    @tree.command(
        name="say",
        description="Send a message in the channel as the bot (Admin only).",
    )
    @app_commands.describe(
        message="Optional text to send immediately without opening modal",
        reply_to="Optional Message ID or Message Link to reply to",
    )
    async def say(
        interaction: discord.Interaction,
        message: Optional[str] = None,
        reply_to: Optional[str] = None,
    ) -> None:
        if not is_user_admin(interaction, config):
            await interaction.response.send_message(
                "❌ You do not have permission to use `/say`. Only server administrators can send messages as the bot.",
                ephemeral=True,
            )
            return

        target_channel = interaction.channel
        if not isinstance(target_channel, discord.abc.Messageable) and interaction.guild and interaction.channel_id:
            target_channel = interaction.guild.get_channel(interaction.channel_id)
        if not isinstance(target_channel, discord.abc.Messageable):
            await interaction.response.send_message("❌ Could not determine channel to send message.", ephemeral=True)
            return

        if not message:
            modal = SayModal(target_channel=target_channel, default_reply_to=reply_to)
            await interaction.response.send_modal(modal)
            return

        await interaction.response.defer(ephemeral=True)
        reply_message = None
        if reply_to:
            m = re.search(r"(\d{15,22})", reply_to.strip())
            if m:
                try:
                    if hasattr(target_channel, "fetch_message"):
                        reply_message = await target_channel.fetch_message(int(m.group(1)))
                except Exception:
                    reply_message = None

        try:
            if reply_message:
                await reply_message.reply(message.strip())
            else:
                await target_channel.send(message.strip())
            await interaction.followup.send("✅ Message sent as bot!", ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f"❌ Failed to send message: {exc}", ephemeral=True)

    # 18. Message Context Menu: Reply as Bot
    @tree.context_menu(name="Reply as Bot")
    async def reply_as_bot_ctx(interaction: discord.Interaction, target_message: discord.Message) -> None:
        if not is_user_admin(interaction, config):
            await interaction.response.send_message(
                "❌ You do not have permission to use this command. Only server administrators can send messages as the bot.",
                ephemeral=True,
            )
            return

        target_channel = interaction.channel or target_message.channel
        modal = SayModal(target_channel=target_channel, default_reply_to=str(target_message.id))
        await interaction.response.send_modal(modal)

    # /backup
    @tree.command(
        name="backup",
        description="Download a copy of the match workbook (Admin only).",
    )
    async def backup(interaction: discord.Interaction) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        if not is_user_admin(interaction, config):
            await interaction.response.send_message(
                "❌ Only server administrators can download the match workbook.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            data = await excel_manager.read_workbook_bytes()
            if data is None:
                await interaction.followup.send("📋 There is no match workbook to back up yet.", ephemeral=True)
                return
            path = excel_manager.workbook_path
            filename = f"{path.stem}_{datetime.now():%Y%m%d_%H%M%S}{path.suffix}"
            await interaction.followup.send(
                "💾 Here is the current match workbook.",
                file=discord.File(fp=io.BytesIO(data), filename=filename),
                ephemeral=True,
            )
            LOGGER.info("Admin %s downloaded a workbook backup", interaction.user.name)
        except (OSError, discord.HTTPException) as exc:
            LOGGER.error("Failed to send workbook backup: %s", exc)
            await interaction.followup.send(f"❌ Could not send the backup: {exc}", ephemeral=True)

    # 19. /help
    @tree.command(
        name="help",
        description="Display a complete list of all bot commands and what each command does.",
    )
    @app_commands.describe(category="Filter commands by category (matches, players, leaderboards, tactics, etc.)")
    @app_commands.choices(category=[
        app_commands.Choice(name="All Commands (Overview)", value="all"),
        app_commands.Choice(name="📸 Match Logging & Management", value="logging"),
        app_commands.Choice(name="📜 Matches & Matchday Analysis", value="matches"),
        app_commands.Choice(name="👤 Player Profiles & Chemistry", value="players"),
        app_commands.Choice(name="🏆 Leaderboards & Accolades", value="leaderboards"),
        app_commands.Choice(name="⚽ Tactics & Predictions", value="tactics"),
        app_commands.Choice(name="⚙️ Utilities & Admin", value="utility"),
        app_commands.Choice(name="🎉 Fun & Community", value="fun"),
    ])
    async def help_cmd(interaction: discord.Interaction, category: Optional[str] = "all") -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        filtered = filter_help_commands(HELP_COMMANDS, category)
        view = HelpPaginationView(filtered, author_id=interaction.user.id, page_size=5)
        embed = view.build_current_page_embed()
        if view.total_pages > 1:
            await interaction.response.send_message(embed=embed, view=view)
        else:
            await interaction.response.send_message(embed=embed)

    # 20. /individual-record
    @tree.command(
        name="individual-record",
        description="View all matches played by a player along with their goal contributions and match IDs.",
    )
    @app_commands.describe(player="Select player from list")
    @app_commands.autocomplete(player=player_autocomplete)
    async def individual_record(interaction: discord.Interaction, player: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        all_matches = await excel_manager.get_all_matches()
        if not all_matches:
            await interaction.response.send_message(
                "📋 No matches recorded yet in the workbook. Submit your first screenshot with `/add-match-image`!",
                ephemeral=True,
            )
            return

        canonical_name = canonicalize_player_name(player)

        # Filter all matches where this player participated
        player_matches: List[Tuple[MatchRecord, PlayerStat]] = []
        for m in all_matches:
            for p in m.player_stats:
                if p.player.lower() == canonical_name.lower() or p.player.lower() == player.lower().strip():
                    player_matches.append((m, p))
                    break

        if not player_matches:
            await interaction.response.send_message(
                f"❌ No matches found for player **{canonical_name}** ({player}). Use `/teammates` to see registered players.",
                ephemeral=True,
            )
            return

        view = IndividualRecordPaginationView(canonical_name, player_matches, author_id=interaction.user.id, page_size=5)
        embed = view.build_current_page_embed()
        if view.total_pages > 1:
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)

    # 21. /highlights
    @tree.command(
        name="highlights",
        description="Show complete stats, scoreline, and player contributions for a specified match ID.",
    )
    @app_commands.describe(match_id="Unique Match ID (e.g. M-20261120-01)")
    async def highlights_cmd(interaction: discord.Interaction, match_id: str) -> None:
        err = check_guild_and_channel(interaction, config)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return

        all_matches = await excel_manager.get_all_matches()
        if not all_matches:
            await interaction.response.send_message(
                "📋 No matches recorded yet in the workbook. Submit your first screenshot with `/add-match-image`!",
                ephemeral=True,
            )
            return

        clean_id = match_id.strip().upper()
        target_match = next((m for m in all_matches if m.match_id.upper() == clean_id), None)

        if not target_match:
            recent_ids = ", ".join(f"`{m.match_id}`" for m in all_matches[-5:])
            await interaction.response.send_message(
                f"❌ Match ID **`{match_id}`** was not found.\n**Recent Match IDs:** {recent_ids}\nUse `/matches` to browse recent games.",
                ephemeral=True,
            )
            return

        home_str, away_str, h_score, a_score = extract_match_teams_and_scores(target_match)
        try:
            banner_buf = render_match_summary_card(
                target_match,
                home_str,
                away_str,
                h_score,
                a_score,
                target_match.result,
            )
            banner_filename = f"highlights_{target_match.match_id}.png"
            banner_file = discord.File(fp=banner_buf, filename=banner_filename)
            await interaction.response.send_message(file=banner_file)
        except Exception as exc:
            LOGGER.warning("Could not render match highlights image: %s; falling back to text embed", exc)
            embed = build_match_highlights_embed(target_match)
            await interaction.response.send_message(embed=embed)
