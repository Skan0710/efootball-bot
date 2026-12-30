"""Players and nicknames added from Discord, saved in players.json next to the workbook."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List

from engagement import JsonStore
from models import (
    CUSTOM_ALIASES,
    PLAYER_CANONICAL_MAP,
    MatchRecord,
    clean_name_key,
    exact_player_for,
    registered_players,
)

PLAYER_NAME_PATTERN = re.compile(r"[A-Za-z0-9_ ]{2,20}")
# Words the team fields treat specially, so they can't be player names
RESERVED_NAMES = {"home", "away", "opponent", "opponents", "none", "xi", "team", "unknown", "player", "and"}


def _store(data_dir: Path) -> JsonStore:
    return JsonStore(Path(data_dir) / "players.json", lambda: {"aliases": {}})


def load_roster(data_dir: Path) -> None:
    """Replaces the in-memory custom players and nicknames with the saved ones."""
    saved = _store(data_dir).load().get("aliases", {})
    CUSTOM_ALIASES.clear()
    CUSTOM_ALIASES.update({str(k): str(v) for k, v in saved.items() if k and v})


def _save(data_dir: Path) -> None:
    _store(data_dir).save({"aliases": dict(sorted(CUSTOM_ALIASES.items()))})


def _check_usable(key: str) -> None:
    if not key:
        raise ValueError("The name needs at least one letter or number.")
    if key in RESERVED_NAMES:
        raise ValueError(f"'{key}' is a reserved word. Pick another name.")


def add_player(data_dir: Path, name: str) -> str:
    """Registers a new player and returns the name as saved."""
    name = " ".join(name.split())
    if not PLAYER_NAME_PATTERN.fullmatch(name) or " and " in f" {name.lower()} ":
        raise ValueError("Use 2-20 letters, numbers, spaces or underscores (not the word 'and').")
    key = clean_name_key(name)
    _check_usable(key)
    existing = exact_player_for(name)
    if existing:
        raise ValueError(f"'{name}' already counts as **{existing}**.")
    CUSTOM_ALIASES[key] = name
    _save(data_dir)
    return name


def check_alias(nickname: str, player: str, matches: List[MatchRecord]) -> dict:
    """Validates a new nickname and reports how many saved matches it would move to the player."""
    nickname = " ".join(nickname.split())
    if not 2 <= len(nickname) <= 32 or any(c in nickname for c in ",&+"):
        raise ValueError("A nickname is 2-32 characters, without commas, '&' or '+'.")
    key = clean_name_key(nickname)
    _check_usable(key)
    target = exact_player_for(player)
    if not target:
        raise ValueError(f"'{player}' isn't a registered player. Add them with `/add-player` first.")
    if key in PLAYER_CANONICAL_MAP:
        raise ValueError(f"'{nickname}' is built in as **{PLAYER_CANONICAL_MAP[key]}** and can't be changed.")
    if any(clean_name_key(p) == key for p in registered_players()):
        raise ValueError(
            f"'{nickname}' is a player's own name. If it was added by mistake, "
            "remove it first with `/alias` and no player."
        )
    if CUSTOM_ALIASES.get(key) == target:
        raise ValueError(f"'{nickname}' already counts as **{target}**.")

    affected = 0
    for m in matches:
        names = {s.player for s in m.player_stats}
        old = {n for n in names if clean_name_key(n) == key}
        if not old:
            continue
        if target in names - old:
            raise ValueError(
                f"'{nickname}' and **{target}** both played in match `{m.match_id}`, so they can't be the same person."
            )
        affected += 1
    return {"nickname": nickname, "key": key, "player": target, "matches": affected}


def add_alias(data_dir: Path, checked: dict) -> None:
    CUSTOM_ALIASES[checked["key"]] = checked["player"]
    _save(data_dir)


def remove_alias(data_dir: Path, nickname: str) -> str:
    """Removes a nickname or player added from Discord; returns who it pointed to."""
    key = clean_name_key(nickname)
    if key in PLAYER_CANONICAL_MAP:
        raise ValueError(f"'{nickname}' is built in and can't be removed.")
    if key not in CUSTOM_ALIASES:
        raise ValueError(f"'{nickname}' was never added, so there's nothing to remove.")
    target = CUSTOM_ALIASES.pop(key)
    _save(data_dir)
    return target
