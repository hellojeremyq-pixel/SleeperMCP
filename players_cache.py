"""
players_cache.py — Disk-backed, 24h-TTL cache of Sleeper's /players/nfl payload.

The full payload is ~5MB. Sleeper's docs say to fetch at most once per day.
Disk cache survives server restarts; in-memory cache survives one server lifetime.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

from sleeper_client import get_all_players

# On Vercel the deployment filesystem is read-only; only /tmp is writable.
if os.environ.get("VERCEL"):
    CACHE_DIR = Path(tempfile.gettempdir()) / "sleepermcp-cache"
else:
    CACHE_DIR = Path(__file__).parent / ".cache"
CACHE_FILE = CACHE_DIR / "players.json"
TTL_SECONDS = 24 * 60 * 60  # 24 hours

_players_in_memory: dict | None = None  # populated lazily


def _is_fresh(path: Path) -> bool:
    """True if the file exists and was written within TTL_SECONDS."""
    if not path.exists():
        return False
    age = time.time() - path.stat().st_mtime
    return age < TTL_SECONDS


async def _load() -> dict:
    """
    Load players from disk if fresh, otherwise fetch + persist.
    Returns the raw {player_id: player_dict} mapping.
    """
    if _is_fresh(CACHE_FILE):
        try:
            return json.loads(CACHE_FILE.read_text())
        except json.JSONDecodeError:
            # Corrupt cache — fall through to refetch
            pass

    players = await get_all_players()
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps(players))
    return players


async def get_players() -> dict:
    """Return the in-memory player dict, loading from disk/network on first call."""
    global _players_in_memory
    if _players_in_memory is None:
        _players_in_memory = await _load()
    return _players_in_memory


async def resolve_player(player_id: str) -> dict:
    """
    Resolve a Sleeper player_id to a compact info dict.
    Returns {} for unknown IDs (e.g. defenses use team codes not numeric IDs;
    free roster slots may be None — caller should filter).
    """
    if not player_id:
        return {}
    players = await get_players()
    p = players.get(str(player_id), {})
    if not p:
        return {"player_id": player_id, "name": f"<unknown:{player_id}>"}
    return {
        "player_id":   player_id,
        "name":        p.get("full_name") or f"{p.get('first_name', '')} {p.get('last_name', '')}".strip(),
        "position":    p.get("position"),
        "team":        p.get("team"),
        "status":      p.get("status"),          # Active / Inactive / Injured Reserve / etc.
        "injury":      p.get("injury_status"),   # Questionable / Doubtful / Out / IR / None
        "age":         p.get("age"),
        "years_exp":   p.get("years_exp"),
    }


async def resolve_players(player_ids: list[str | None]) -> list[dict]:
    """Bulk resolve. Filters out None entries (empty roster slots)."""
    return [await resolve_player(pid) for pid in player_ids if pid]


async def find_by_name(query: str, position: str | None = None, limit: int = 10) -> list[dict]:
    """Substring search by full_name. Optional position filter."""
    players = await get_players()
    query_lc = query.lower().strip()
    matches: list[dict] = []
    for pid, p in players.items():
        full = (p.get("full_name") or "").lower()
        if query_lc not in full:
            continue
        if position and p.get("position") != position.upper():
            continue
        matches.append({
            "player_id": pid,
            "name":      p.get("full_name"),
            "position":  p.get("position"),
            "team":      p.get("team"),
            "status":    p.get("status"),
        })
        if len(matches) >= limit:
            break
    return matches
