"""Bidirectional sync script between local data/matches.xlsx and Supabase Postgres.

Usage:
    python scripts/sync_supabase.py push   # Upload all matches from data/matches.xlsx to Supabase
    python scripts/sync_supabase.py pull   # Download matches from Supabase and merge into data/matches.xlsx

Requires environment variables (in .env or shell):
    SUPABASE_URL=https://<project-ref>.supabase.co
    SUPABASE_SERVICE_ROLE_KEY=<service-role-key>
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "src"))

import openpyxl  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from excel_manager import ExcelManager  # noqa: E402
from models import MatchRecord, MatchResult, PlayerStat, canonicalize_player_name  # noqa: E402


def _get_supabase_creds() -> tuple[str, str]:
    load_dotenv(ROOT_DIR / ".env")
    load_dotenv(ROOT_DIR / "web" / ".env.local")
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise RuntimeError(
            "Missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY in .env / web/.env.local"
        )
    return url, key


def _supabase_request(
    method: str,
    url: str,
    key: str,
    path: str,
    payload: object | None = None,
    extra_headers: dict[str, str] | None = None,
) -> object:
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(f"{url}/rest/v1/{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Supabase HTTP {exc.code}: {err_body}") from exc


def push_to_supabase(workbook_path: Path) -> None:
    url, key = _get_supabase_creds()
    em = ExcelManager(workbook_path)
    matches = em._sync_get_all_matches()
    if not matches:
        print("No matches found in workbook.")
        return

    rows = [
        {
            "match_id": m.match_id,
            "played_at": m.date,
            "result": m.result.value,
            "submitted_by": m.submitted_by,
            "screenshot_ref": m.screenshot_ref,
            "notes": m.notes,
            "player_stats": [
                {
                    "player": canonicalize_player_name(p.player),
                    "goals": int(p.goals),
                    "assists": int(p.assists),
                    "result": p.result.value,
                }
                for p in m.player_stats
            ],
        }
        for m in matches
    ]

    _supabase_request(
        "POST",
        url,
        key,
        "matches?on_conflict=match_id",
        payload=rows,
        extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    )
    print(f"Pushed {len(rows)} matches from {workbook_path} to Supabase.")


def pull_from_supabase(workbook_path: Path) -> None:
    url, key = _get_supabase_creds()
    remote_rows = _supabase_request(
        "GET",
        url,
        key,
        "matches?select=match_id,played_at,result,submitted_by,screenshot_ref,notes,player_stats&order=played_at.asc",
    )
    if not isinstance(remote_rows, list):
        print("Unexpected response from Supabase.")
        return

    em = ExcelManager(workbook_path)
    backup = em.create_backup()
    if backup:
        print(f"Backup created: {backup}")

    wb = openpyxl.load_workbook(workbook_path)
    ws_m = wb["Matches"]
    existing_ids: dict[str, int] = {}
    for r in range(2, ws_m.max_row + 1):
        mid = str(ws_m.cell(r, 1).value or "").strip()
        if mid:
            existing_ids[mid] = r

    added = 0
    updated = 0
    for row in remote_rows:
        mid = str(row["match_id"]).strip()
        p_stats_json = json.dumps(row.get("player_stats") or [])
        values = [
            mid,
            row.get("played_at", ""),
            row.get("result", "Home Win"),
            row.get("submitted_by", "Web"),
            row.get("screenshot_ref", ""),
            row.get("notes", ""),
            p_stats_json,
        ]
        if mid in existing_ids:
            r_idx = existing_ids[mid]
            for c_idx, val in enumerate(values, start=1):
                ws_m.cell(r_idx, c_idx).value = val
            updated += 1
        else:
            ws_m.append(values)
            added += 1

    em._sync_recalculate_all_sheets(wb)
    wb.save(workbook_path)
    print(f"Pulled {len(remote_rows)} matches from Supabase (added: {added}, updated: {updated}).")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("push", "pull"):
        print("Usage: python scripts/sync_supabase.py [push|pull]")
        sys.exit(1)

    wb_path = ROOT_DIR / "data" / "matches.xlsx"
    if sys.argv[1] == "push":
        push_to_supabase(wb_path)
    else:
        pull_from_supabase(wb_path)


if __name__ == "__main__":
    main()
