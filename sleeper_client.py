"""
sleeper_client.py — Async wrapper around the Sleeper public API.

Stateless. No caching. No MCP knowledge. Returns parsed JSON.
Sleeper API docs: https://docs.sleeper.com/
"""
from __future__ import annotations

import httpx

BASE_URL = "https://api.sleeper.app/v1"
HEADERS = {"User-Agent": "sleeperMCP/1.0 (Fantasy GM MCP; contact: mcp@example.com)"}
TIMEOUT = 20  # seconds; players.json is ~5MB so allow extra time


async def _get(path: str) -> dict | list:
    """Internal GET helper. Raises httpx.HTTPStatusError on non-2xx."""
    async with httpx.AsyncClient(headers=HEADERS, timeout=TIMEOUT) as client:
        resp = await client.get(f"{BASE_URL}{path}")
        resp.raise_for_status()
        return resp.json()


# ── User / league lookup ───────────────────────────────────────────────────────

async def get_user(username_or_id: str) -> dict:
    """GET /user/{username_or_id} — resolve username to user object (incl. user_id)."""
    return await _get(f"/user/{username_or_id}")


async def get_user_leagues(user_id: str, season: str, sport: str = "nfl") -> list:
    """GET /user/{user_id}/leagues/{sport}/{season}"""
    return await _get(f"/user/{user_id}/leagues/{sport}/{season}")


async def get_league(league_id: str) -> dict:
    """GET /league/{league_id}"""
    return await _get(f"/league/{league_id}")


async def get_league_users(league_id: str) -> list:
    """GET /league/{league_id}/users"""
    return await _get(f"/league/{league_id}/users")


async def get_league_rosters(league_id: str) -> list:
    """GET /league/{league_id}/rosters"""
    return await _get(f"/league/{league_id}/rosters")


# ── Matchups / state ───────────────────────────────────────────────────────────

async def get_matchups(league_id: str, week: int) -> list:
    """GET /league/{league_id}/matchups/{week}"""
    return await _get(f"/league/{league_id}/matchups/{week}")


async def get_nfl_state() -> dict:
    """GET /state/nfl — current week, season, season_type."""
    return await _get("/state/nfl")


async def get_transactions(league_id: str, round_: int) -> list:
    """GET /league/{league_id}/transactions/{round} — round ≈ week."""
    return await _get(f"/league/{league_id}/transactions/{round_}")


# ── Players / stats / trends ───────────────────────────────────────────────────

async def get_all_players(sport: str = "nfl") -> dict:
    """GET /players/{sport} — ~5MB. Use sparingly; cache for 24h."""
    return await _get(f"/players/{sport}")


async def get_player_stats_for_week(season: str, week: int, sport: str = "nfl") -> dict:
    """GET /stats/{sport}/regular/{season}/{week} — per-player weekly stats."""
    return await _get(f"/stats/{sport}/regular/{season}/{week}")


async def get_player_projections_for_week(season: str, week: int, sport: str = "nfl") -> dict:
    """
    GET /projections/{sport}/regular/{season}/{week} — per-player weekly projections.

    UNDOCUMENTED endpoint used by the Sleeper app and many community tools.
    Returns ~9k players keyed by player_id with projected stats including
    pts_ppr / pts_half_ppr / pts_std plus volume stats (pass_yd, rush_yd,
    rec, etc.). May change without notice — be ready to handle a 4xx.
    """
    return await _get(f"/projections/{sport}/regular/{season}/{week}")


async def get_trending_players(kind: str = "add", sport: str = "nfl",
                                lookback_hours: int = 24, limit: int = 25) -> list:
    """
    GET /players/{sport}/trending/{add|drop}
    Query params: lookback_hours, limit
    """
    async with httpx.AsyncClient(headers=HEADERS, timeout=TIMEOUT) as client:
        resp = await client.get(
            f"{BASE_URL}/players/{sport}/trending/{kind}",
            params={"lookback_hours": lookback_hours, "limit": limit},
        )
        resp.raise_for_status()
        return resp.json()
