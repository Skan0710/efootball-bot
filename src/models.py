"""Domain models and data structures for eFootball Co-op Statistics."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Dict, List, Optional


PLAYER_CANONICAL_MAP: Dict[str, str] = {
    # Lilly (lillym, lilym, lilly, maple)
    "lilly": "Lilly",
    "lillym": "Lilly",
    "lilym": "Lilly",
    "maple": "Lilly",
    # Annie (AnnieSynx, annie)
    "annie": "Annie",
    "anniesynx": "Annie",
    # Son (Son, Naka, SoNaka, sonaka)
    "son": "Son",
    "sonaka": "Son",
    "naka": "Son",
    # Suri (SuriBG, Suri, SuriBG6)
    "suri": "Suri",
    "suribg": "Suri",
    "suribg6": "Suri",
    # Skan (SkanxPrznt07, SkanRocky, skan)
    "skan": "Skan",
    "skanrocky": "Skan",
    "skanxprznt07": "Skan",
    # Azlan (Azlan, Azlan19Siuu)
    "azlan": "Azlan",
    "azlan19siuu": "Azlan",
    # Jonny (Jonny, JonnyH, itsJonnyH, itsJonaldinhoH, Jonaldinho)
    "jonny": "Jonny",
    "jonnyh": "Jonny",
    "itsjonnyh": "Jonny",
    "itsjonaldinhoh": "Jonny",
    "jonaldinho": "Jonny",
    "jonaldinhoh": "Jonny",
    # Ashy (Ashy, MrAshy21)
    "ashy": "Ashy",
    "mrashy21": "Ashy",
    # Roshan (Roshan, 16_roshan, Roshan16)
    "roshan": "Roshan",
    "16roshan": "Roshan",
    "roshan16": "Roshan",
    # Ishaan (Ishaan, yeehawww_10, yeehaw)
    "ishaan": "Ishaan",
    "yeehawww10": "Ishaan",
    "yeehawww": "Ishaan",
    "yeehaw": "Ishaan",
    # Harold (Harold, HaroldGK - 99 OVR Tribute GK)
    "harold": "Harold",
    "haroldgk": "Harold",
    # Aakash (Aakash, AakashAsh11, AakashAsh)
    "aakash": "Aakash",
    "aakashash11": "Aakash",
    "aakashash": "Aakash",
    # Shallowe (Shallowe, ShalloweGG)
    "shallowe": "Shallowe",
    "shallowegg": "Shallowe",
}


# Players and nicknames added with /add-player and /alias (cleaned nickname -> player)
CUSTOM_ALIASES: Dict[str, str] = {}


def clean_name_key(name: str) -> str:
    """The form names are compared in: letters and digits only, lowercase."""
    return re.sub(r"[^a-zA-Z0-9]", "", name or "").lower()


def exact_player_for(name: str) -> Optional[str]:
    """The registered player this exact name or nickname belongs to, without any guessing."""
    key = clean_name_key(name)
    return PLAYER_CANONICAL_MAP.get(key) or CUSTOM_ALIASES.get(key)


def registered_players() -> List[str]:
    return sorted(set(PLAYER_CANONICAL_MAP.values()) | set(CUSTOM_ALIASES.values()), key=str.lower)


def canonicalize_player_name(name: str) -> str:
    """Maps player name variants and OCR artifacts to canonical registered player names.

    Ensures that aliases like 'lillym', 'maple', 'AnnieSynx', 'SoNaka', 'Son', 'SuriBG',
    'SkanRocky', 'Azlan19Siuu', 'JonnyH', 'itsJonnyH', 'itsJonaldinhoH', 'MrAshy21',
    etc. all resolve to single canonical identities.
    """
    if not name:
        return ""

    raw = name.strip()
    clean = clean_name_key(raw)

    registered = exact_player_for(raw)
    if registered:
        return registered

    # Prefix / stem checks for OCR variations and noise
    if "ashy" in clean:
        return "Ashy"
    if "roshan" in clean:
        return "Roshan"
    if "yeehaw" in clean or "ishaan" in clean:
        return "Ishaan"
    if "aakash" in clean:
        return "Aakash"
    if "shallowe" in clean:
        return "Shallowe"
    if "harold" in clean:
        return "Harold"
    if "jonny" in clean or "jonaldinho" in clean:
        return "Jonny"
    if clean.startswith("azlan"):
        return "Azlan"
    if clean.startswith("skan"):
        return "Skan"
    if clean.startswith("suribg") or clean.startswith("suri"):
        return "Suri"
    if clean.startswith("lilly") or clean.startswith("lily") or clean.startswith("maple"):
        return "Lilly"
    if clean.startswith("annie"):
        return "Annie"
    if clean == "son" or clean.startswith("sonaka") or clean.startswith("naka"):
        return "Son"

    return raw


def parse_players_from_team_param(team_param: Optional[str]) -> List[str]:
    """Parses player names if user provided a string like 'S1 and S2', 'S1 & S2', 'S1, S2'."""
    if not team_param:
        return []
    s = team_param.strip()
    if s.lower() in ("home", "away", "opponent", "opponents", "none", "xi", "team"):
        return []
    parts = re.split(r"\s+(?:and|&|\+)\s*|,\s*", s, flags=re.IGNORECASE)
    return [canonicalize_player_name(p.strip()) for p in parts if p.strip()]


class MatchResult(str, Enum):
    """Result of an eFootball match."""

    HOME_WIN = "Home Win"
    AWAY_WIN = "Away Win"
    DRAW = "Draw"
    WIN = "Win"
    LOSS = "Loss"

    @classmethod
    def from_str(cls, value: str) -> MatchResult:
        normalized = value.strip().lower()
        if normalized == "home win":
            return cls.HOME_WIN
        elif normalized == "away win":
            return cls.AWAY_WIN
        elif normalized == "win":
            return cls.WIN
        elif normalized == "loss":
            return cls.LOSS
        elif normalized == "draw":
            return cls.DRAW

        for member in cls:
            if member.value.lower() == normalized:
                return member
        raise ValueError(f"Invalid match result '{value}'. Must be Home Win, Away Win, or Draw.")


class LeaderboardCategory(str, Enum):
    """Categories available for ranking players on the leaderboard."""

    GOALS = "Goals"
    ASSISTS = "Assists"
    GA = "G/A"
    WINS = "Wins"
    LOSSES = "Losses"
    DRAWS = "Draws"
    WIN_RATE = "Win rate"
    MATCHES_PLAYED = "Matches played"
    GPG = "GPG"
    APG = "APG"
    GAPG = "GAPG"
    HATTRICK = "Hattrick"
    CLEAN_SHEETS = "Clean Sheets"

    @classmethod
    def from_str(cls, value: str) -> LeaderboardCategory:
        norm = value.strip().lower()
        if "clean sheet" in norm or "cleansheet" in norm or norm in ("cs", "clean"):
            return cls.CLEAN_SHEETS
        if "hattrick" in norm or "hat-trick" in norm or "hat trick" in norm:
            return cls.HATTRICK
        if "gapg" in norm or "g/a per" in norm or "ga per" in norm:
            return cls.GAPG
        if "gpg" in norm or "goals per" in norm:
            return cls.GPG
        if "apg" in norm or "assists per" in norm:
            return cls.APG
        if norm in ("g/a", "ga", "g_a") or "goals + assists" in norm or "g+a" in norm:
            return cls.GA
        if "goal" in norm:
            return cls.GOALS
        if "assist" in norm:
            return cls.ASSISTS
        if "win rate" in norm or "winrate" in norm or "%" in norm:
            return cls.WIN_RATE
        if "win" in norm:
            return cls.WINS
        if "loss" in norm:
            return cls.LOSSES
        if "draw" in norm:
            return cls.DRAWS
        if "match" in norm or "played" in norm or "mp" in norm:
            return cls.MATCHES_PLAYED

        for member in cls:
            if member.value.lower() == norm or member.name.lower() == norm:
                return member
        return cls.GOALS


@dataclass
class PlayerStat:
    """Individual player performance record within a single match."""

    player: str
    goals: int
    assists: int
    result: MatchResult

    def __post_init__(self) -> None:
        self.player = canonicalize_player_name(self.player)
        if not self.player:
            raise ValueError("Player name cannot be empty.")
        if self.goals < 0:
            raise ValueError(f"Goals cannot be negative, got {self.goals}.")
        if self.assists < 0:
            raise ValueError(f"Assists cannot be negative, got {self.assists}.")
        if not isinstance(self.result, MatchResult):
            self.result = MatchResult.from_str(str(self.result))


@dataclass
class MatchRecord:
    """Complete match record including participating players and metadata."""

    match_id: str
    date: str
    result: MatchResult
    submitted_by: str
    screenshot_ref: str = ""
    notes: str = ""
    player_stats: List[PlayerStat] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.match_id = self.match_id.strip()
        if not self.match_id:
            raise ValueError("Match ID cannot be empty.")
        if not isinstance(self.result, MatchResult):
            self.result = MatchResult.from_str(str(self.result))
        self.submitted_by = self.submitted_by.strip()
        if not self.submitted_by:
            raise ValueError("SubmittedBy user cannot be empty.")


@dataclass
class PlayerAggregateRecord:
    """Calculated historical career statistics for an individual player."""

    player: str
    matches_played: int = 0
    goals: int = 0
    assists: int = 0
    wins: int = 0
    losses: int = 0
    draws: int = 0
    win_rate: float = 0.0
    loss_rate: float = 0.0
    draw_rate: float = 0.0
    ga: int = 0
    gpg: float = 0.0
    apg: float = 0.0
    gapg: float = 0.0
    hattricks: int = 0
    clean_sheets: int = 0

    @classmethod
    def compute(
        cls,
        player: str,
        matches_played: int,
        goals: int,
        assists: int,
        wins: int,
        losses: int,
        draws: int,
        hattricks: int = 0,
        clean_sheets: int = 0,
    ) -> PlayerAggregateRecord:
        """Computes win, loss, and draw rates safely avoiding division by zero."""
        ga = goals + assists
        if matches_played > 0:
            w_rate = round((wins / matches_played) * 100.0, 1)
            l_rate = round((losses / matches_played) * 100.0, 1)
            d_rate = round((draws / matches_played) * 100.0, 1)
            gpg = round(goals / matches_played, 2)
            apg = round(assists / matches_played, 2)
            gapg = round(ga / matches_played, 2)
        else:
            w_rate = 0.0
            l_rate = 0.0
            d_rate = 0.0
            gpg = 0.0
            apg = 0.0
            gapg = 0.0

        return cls(
            player=player,
            matches_played=matches_played,
            goals=goals,
            assists=assists,
            wins=wins,
            losses=losses,
            draws=draws,
            win_rate=w_rate,
            loss_rate=l_rate,
            draw_rate=d_rate,
            ga=ga,
            gpg=gpg,
            apg=apg,
            gapg=gapg,
            hattricks=hattricks,
            clean_sheets=clean_sheets,
        )


@dataclass
class OCRPlayerCandidate:
    """Intermediate candidate extracted from screenshot OCR before user confirmation."""

    player: str
    goals: int
    assists: int
    confidence_note: str = ""

    def __post_init__(self) -> None:
        self.player = canonicalize_player_name(self.player)
