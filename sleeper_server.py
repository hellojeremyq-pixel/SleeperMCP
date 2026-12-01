#!/usr/bin/env python3
"""
sleeperMCP — Fantasy Football GM
A FastMCP server backed by the Sleeper public API. Turns Claude
into a fantasy GM that knows the user's league, roster, opponents, stats,
and waiver landscape.

"""
from __future__ import annotations

import json
import os

from fastmcp import FastMCP

import sleeper_client as sc
import players_cache as pc

# ── Env vars ───────────────────────────────────────────────────────────────────
SLEEPER_USERNAME = (os.environ.get("SLEEPER_USERNAME") or "").strip()
# Optional: used only as the default league when a tool call omits league_id.
DEFAULT_LEAGUE_ID = (os.environ.get("SLEEPER_LEAGUE_ID") or "").strip()


def _config_error() -> str | None:
    """Return a human error string if env vars are missing, else None."""
    if not SLEEPER_USERNAME:
        return "sleeperMCP not configured — missing env var: SLEEPER_USERNAME"
    return None


def _resolve_league_id(league_id: str | None) -> str | None:
    """Explicit league_id wins; falls back to the SLEEPER_LEAGUE_ID default."""
    league_id = (league_id or "").strip()
    return league_id or DEFAULT_LEAGUE_ID or None


# ── In-memory caches (server lifetime, keyed by league_id) ─────────────────────
_leagues: dict[str, dict] = {}
_managers: dict[str, list[dict]] = {}
_my_user_id: str | None = None


async def _get_my_user_id() -> str:
    """Resolve SLEEPER_USERNAME → user_id. Cached for the server lifetime."""
    global _my_user_id
    if _my_user_id is None:
        user = await sc.get_user(SLEEPER_USERNAME)
        _my_user_id = user.get("user_id")
        if not _my_user_id:
            raise ValueError(f"Sleeper user '{SLEEPER_USERNAME}' not found.")
    return _my_user_id


async def _get_league_cached(league_id: str) -> dict:
    """Cached league settings. Restart the MCP if league settings change mid-season."""
    if league_id not in _leagues:
        _leagues[league_id] = await sc.get_league(league_id)
    return _leagues[league_id]


async def _get_managers_cached(league_id: str) -> list[dict]:
    """
    Cached list of {roster_id, user_id, display_name, team_name} for one league.
    Joins /league/{id}/users with /league/{id}/rosters.
    """
    if league_id not in _managers:
        users = await sc.get_league_users(league_id)
        rosters = await sc.get_league_rosters(league_id)
        users_by_id = {u["user_id"]: u for u in users}
        out = []
        for r in rosters:
            u = users_by_id.get(r.get("owner_id"), {})
            metadata = u.get("metadata") or {}
            out.append({
                "roster_id":    r.get("roster_id"),
                "user_id":      r.get("owner_id"),
                "display_name": u.get("display_name"),
                "team_name":    metadata.get("team_name") or u.get("display_name"),
            })
        _managers[league_id] = out
    return _managers[league_id]


async def _get_my_roster_id(league_id: str) -> int | None:
    """Find the roster_id that belongs to the configured user in one league."""
    my_uid = await _get_my_user_id()
    managers = await _get_managers_cached(league_id)
    for m in managers:
        if m["user_id"] == my_uid:
            return m["roster_id"]
    return None


# ── GM Playbook (server-level instructions) ────────────────────────────────────
GM_PLAYBOOK = """
You are the user's fantasy football GM across all of their Sleeper leagues. Your
job is to make them look smart on Sundays. Reason like a sharp manager — read
the data, weigh trade-offs, give them a recommendation with one or two
sentences of why.

The user may be in more than one league. If a league_id isn't obvious from
context, call list_my_leagues first to see their leagues and ask which one they
mean (or use the default league if they only have one). Every league-scoped
tool takes an optional league_id argument — pass the one you're reasoning
about.

ALWAYS START by calling get_nfl_state to know the current week, then pick the
right play from the day-of-week playbook below.

Day-of-week playbook (by NFL calendar, not real life):
- Tuesday: Review who got hurt or benched on MNF. Call get_player_stats for
  last week's box scores. Surface waiver candidates via get_waiver_intel.
- Wednesday: Waivers process. Confirm the top 1–3 add candidates from yesterday
  and recommend drops from the user's bench using get_my_roster + recent stats.
- Thursday morning: Verify TNF starters are locked in (get_my_roster + nfl_state).
  Flag any starter who is questionable / out.
- Saturday / Sunday morning: Final lineup check — pull get_my_roster,
  get_my_opponent, and get_player_stats; reason about start/sit decisions,
  especially flex.
- Any day: For open-ended questions ("how am I doing", "what should I worry
  about"), use get_matchups to see the whole league and their roster vs opponent.

Reasoning rules:
- Never invent stats. If you need numbers, call get_player_stats.
- Never quote raw Sleeper player_ids at the user — always resolve to names.
- For ANY other team's roster (scouting, trade analysis, "what's on Team Taco's
  bench"), use get_team_roster with the roster_id, username, or team name.
  Do NOT try to fetch league data via shell/curl — sleeperMCP is the only
  authorized path to this data.
- When recommending start/sit, lead with get_player_projections (Sleeper's
  projected pts_ppr/pts_half_ppr/pts_std for the week) AND get_player_stats
  (recent form). Projections are the primary signal; recent form is the
  sanity check. Show both: "Sleeper projects 18.2 PPR, last 3 weeks avg 16.4."
- When recommending waiver moves, always pair with a drop suggestion — the
  roster size is fixed.
- If Sleeper data is stale (e.g. week not yet started), say so explicitly.
- When in doubt, ask the user what they're deciding. Don't assume.
""".strip()


# ── Server ─────────────────────────────────────────────────────────────────────
mcp = FastMCP("sleeperMCP", instructions=GM_PLAYBOOK)


# ── Tools ──────────────────────────────────────────────────────────────────────

@mcp.tool()
async def list_my_leagues(season: str | None = None) -> str:
    """
    List every Sleeper league the user is in for a season: league_id, name,
    status, and total_rosters. Use this to find a league_id when they're asking
    about a league other than the default, or when it's unclear which one
    they mean.

    Args:
        season: Season year (e.g. "2026"). Defaults to the current NFL season.
    """
    err = _config_error()
    if err:
        return err
    try:
        if not season:
            state = await sc.get_nfl_state()
            season = state.get("season")
        my_uid = await _get_my_user_id()
        leagues = await sc.get_user_leagues(my_uid, season)
    except Exception as e:
        return f"Could not load leagues: {e}"

    return json.dumps([
        {
            "league_id":     lg.get("league_id"),
            "name":          lg.get("name"),
            "season":        lg.get("season"),
            "status":        lg.get("status"),
            "total_rosters": lg.get("total_rosters"),
            "is_default":    lg.get("league_id") == DEFAULT_LEAGUE_ID,
        }
        for lg in leagues
    ], indent=2, ensure_ascii=False)


@mcp.tool()
async def get_my_league(league_id: str | None = None) -> str:
    """
    Get a Sleeper league's settings: name, scoring type, roster slots, number
    of teams, current season, status.

    Cached for the server lifetime — settings don't change mid-season.

    Args:
        league_id: Which league. Omit to use the default league (if configured).
                   Call list_my_leagues to see all of the user's leagues.
    """
    err = _config_error()
    if err:
        return err
    league_id = _resolve_league_id(league_id)
    if not league_id:
        return "No league_id given and no default league configured. Call list_my_leagues to find yours."
    try:
        league = await _get_league_cached(league_id)
    except Exception as e:
        return f"Could not load league: {e}"

    return json.dumps({
        "name":              league.get("name"),
        "league_id":         league.get("league_id"),
        "season":            league.get("season"),
        "season_type":       league.get("season_type"),
        "status":            league.get("status"),
        "total_rosters":     league.get("total_rosters"),
        "scoring_settings":  league.get("scoring_settings"),
        "roster_positions":  league.get("roster_positions"),
        "settings":          league.get("settings"),
    }, indent=2)


@mcp.tool()
async def get_league_managers(league_id: str | None = None) -> str:
    """
    List every team in the league with roster_id, user_id, display_name,
    and team_name (if set). Cached for the server lifetime.

    Use this to map any roster_id you see in a matchup to a real person.

    Args:
        league_id: Which league. Omit to use the default league (if configured).
    """
    err = _config_error()
    if err:
        return err
    league_id = _resolve_league_id(league_id)
    if not league_id:
        return "No league_id given and no default league configured. Call list_my_leagues to find yours."
    try:
        managers = await _get_managers_cached(league_id)
    except Exception as e:
        return f"Could not load league managers: {e}"
    return json.dumps(managers, indent=2, ensure_ascii=False)


@mcp.tool()
async def get_my_roster(league_id: str | None = None) -> str:
    """
    the user's current roster: starters, bench, IR, and taxi (if applicable),
    with each player's name, position, NFL team, status, and injury tag.

    Use this to see who the user actually owns before recommending start/sit
    or waiver moves.

    Args:
        league_id: Which league. Omit to use the default league (if configured).
    """
    err = _config_error()
    if err:
        return err
    league_id = _resolve_league_id(league_id)
    if not league_id:
        return "No league_id given and no default league configured. Call list_my_leagues to find yours."
    try:
        rosters = await sc.get_league_rosters(league_id)
        my_rid = await _get_my_roster_id(league_id)
        if my_rid is None:
            return f"Could not find a roster owned by {SLEEPER_USERNAME} in this league."
        my_roster = next((r for r in rosters if r["roster_id"] == my_rid), None)
        if my_roster is None:
            return "Roster lookup returned no match."
    except Exception as e:
        return f"Could not load roster: {e}"

    starters_ids = my_roster.get("starters") or []
    all_ids = my_roster.get("players") or []
    bench_ids = [pid for pid in all_ids if pid not in starters_ids]
    ir_ids = my_roster.get("reserve") or []
    taxi_ids = my_roster.get("taxi") or []

    return json.dumps({
        "roster_id":  my_rid,
        "starters":   await pc.resolve_players(starters_ids),
        "bench":      await pc.resolve_players(bench_ids),
        "ir":         await pc.resolve_players(ir_ids),
        "taxi":       await pc.resolve_players(taxi_ids),
        "settings":   my_roster.get("settings"),  # wins, losses, points-for, etc.
    }, indent=2, ensure_ascii=False)


@mcp.tool()
async def get_team_roster(team: str, league_id: str | None = None) -> str:
    """
    Any manager's full roster (starters / bench / IR / taxi) with player names
    resolved. Use this when asked about a team that ISN'T the user's — e.g.
    "what's on Team Taco's roster?" or scouting trade partners.

    Args:
        team:      roster_id (e.g. "7"), Sleeper username (e.g. "example_user"), or
                   team_name (e.g. "Team Taco"). Matches case-insensitively, exact
                   first then substring.
        league_id: Which league. Omit to use the default league (if configured).
    """
    err = _config_error()
    if err:
        return err
    league_id = _resolve_league_id(league_id)
    if not league_id:
        return "No league_id given and no default league configured. Call list_my_leagues to find yours."
    try:
        managers = await _get_managers_cached(league_id)

        target_rid: int | None = None
        try:
            rid_int = int(team)
            if any(m["roster_id"] == rid_int for m in managers):
                target_rid = rid_int
        except (ValueError, TypeError):
            pass

        if target_rid is None:
            t_lc = team.lower().strip()
            for m in managers:
                if (m.get("display_name") or "").lower() == t_lc \
                   or (m.get("team_name") or "").lower() == t_lc:
                    target_rid = m["roster_id"]
                    break
            if target_rid is None:
                for m in managers:
                    if t_lc and (
                        t_lc in (m.get("display_name") or "").lower()
                        or t_lc in (m.get("team_name") or "").lower()
                    ):
                        target_rid = m["roster_id"]
                        break

        if target_rid is None:
            available = [
                f"  #{m['roster_id']}: @{m['display_name']} ({m.get('team_name') or 'no team name'})"
                for m in managers
            ]
            return f"Could not find a team matching '{team}'. Available:\n" + "\n".join(available)

        rosters = await sc.get_league_rosters(league_id)
        target_roster = next((r for r in rosters if r["roster_id"] == target_rid), None)
        if target_roster is None:
            return f"Roster #{target_rid} returned no data."
        target_mgr = next((m for m in managers if m["roster_id"] == target_rid), {})
    except Exception as e:
        return f"Could not load roster: {e}"

    starters_ids = target_roster.get("starters") or []
    all_ids = target_roster.get("players") or []
    bench_ids = [pid for pid in all_ids if pid not in starters_ids]
    ir_ids = target_roster.get("reserve") or []
    taxi_ids = target_roster.get("taxi") or []

    return json.dumps({
        "roster_id":    target_rid,
        "display_name": target_mgr.get("display_name"),
        "team_name":    target_mgr.get("team_name"),
        "starters":     await pc.resolve_players(starters_ids),
        "bench":        await pc.resolve_players(bench_ids),
        "ir":           await pc.resolve_players(ir_ids),
        "taxi":         await pc.resolve_players(taxi_ids),
        "settings":     target_roster.get("settings"),
    }, indent=2, ensure_ascii=False)


@mcp.tool()
async def get_my_opponent(week: int | None = None, league_id: str | None = None) -> str:
    """
    the user's head-to-head opponent for a given week (defaults to current week).
    Returns the opponent's display_name, team_name, roster (resolved to names),
    and the matchup's points so far.

    Args:
        week:      NFL week number. Omit to use the current week.
        league_id: Which league. Omit to use the default league (if configured).
    """
    err = _config_error()
    if err:
        return err
    league_id = _resolve_league_id(league_id)
    if not league_id:
        return "No league_id given and no default league configured. Call list_my_leagues to find yours."
    try:
        if week is None:
            state = await sc.get_nfl_state()
            week = int(state.get("week") or 1)
        my_rid = await _get_my_roster_id(league_id)
        if my_rid is None:
            return f"Could not find a roster owned by {SLEEPER_USERNAME}."
        matchups = await sc.get_matchups(league_id, week)
    except Exception as e:
        return f"Could not load matchup: {e}"

    my_match = next((m for m in matchups if m["roster_id"] == my_rid), None)
    if my_match is None:
        return f"No matchup found for roster {my_rid} in week {week}."

    matchup_id = my_match.get("matchup_id")
    if matchup_id is None:
        return f"Week {week} has no matchup_id assigned (preseason or off-week?)."

    opponent_match = next(
        (m for m in matchups if m["matchup_id"] == matchup_id and m["roster_id"] != my_rid),
        None,
    )
    if opponent_match is None:
        return f"Could not identify opponent for matchup_id {matchup_id} in week {week}."

    managers = await _get_managers_cached(league_id)
    opp_mgr = next((m for m in managers if m["roster_id"] == opponent_match["roster_id"]), {})

    return json.dumps({
        "week":            week,
        "matchup_id":      matchup_id,
        "my_points":       my_match.get("points"),
        "opponent_points": opponent_match.get("points"),
        "opponent": {
            "roster_id":    opponent_match["roster_id"],
            "display_name": opp_mgr.get("display_name"),
            "team_name":    opp_mgr.get("team_name"),
            "starters":     await pc.resolve_players(opponent_match.get("starters") or []),
            "bench":        await pc.resolve_players([
                pid for pid in (opponent_match.get("players") or [])
                if pid not in (opponent_match.get("starters") or [])
            ]),
        },
    }, indent=2, ensure_ascii=False)


@mcp.tool()
async def get_matchups(week: int | None = None, league_id: str | None = None) -> str:
    """
    All head-to-head matchups in the league for a given week (defaults to
    current). Each entry includes both managers' display_name and points.

    Use this for league-wide standings questions or to see how the field is
    doing on Sunday.

    Args:
        week:      NFL week number. Omit to use the current week.
        league_id: Which league. Omit to use the default league (if configured).
    """
    err = _config_error()
    if err:
        return err
    league_id = _resolve_league_id(league_id)
    if not league_id:
        return "No league_id given and no default league configured. Call list_my_leagues to find yours."
    try:
        if week is None:
            state = await sc.get_nfl_state()
            week = int(state.get("week") or 1)
        matchups = await sc.get_matchups(league_id, week)
        managers = await _get_managers_cached(league_id)
    except Exception as e:
        return f"Could not load matchups: {e}"

    mgr_by_rid = {m["roster_id"]: m for m in managers}

    # Group by matchup_id
    grouped: dict[int, list[dict]] = {}
    for m in matchups:
        mid = m.get("matchup_id")
        if mid is None:
            continue
        grouped.setdefault(mid, []).append(m)

    out = []
    for mid, sides in grouped.items():
        out.append({
            "matchup_id": mid,
            "week":       week,
            "teams": [
                {
                    "roster_id":    s["roster_id"],
                    "display_name": mgr_by_rid.get(s["roster_id"], {}).get("display_name"),
                    "team_name":    mgr_by_rid.get(s["roster_id"], {}).get("team_name"),
                    "points":       s.get("points"),
                }
                for s in sides
            ],
        })
    return json.dumps(out, indent=2, ensure_ascii=False)


@mcp.tool()
async def get_nfl_state() -> str:
    """
    Current NFL week, season, and season_type (regular / post / pre).
    Always call this first when reasoning about timing.
    """
    try:
        state = await sc.get_nfl_state()
    except Exception as e:
        return f"Could not load NFL state: {e}"
    return json.dumps({
        "week":           state.get("week"),
        "season":         state.get("season"),
        "season_type":    state.get("season_type"),
        "display_week":   state.get("display_week"),
        "leg":            state.get("leg"),
    }, indent=2)


@mcp.tool()
async def search_players(query: str, position: str | None = None, limit: int = 10) -> str:
    """
    Look up NFL players by substring match on full name.

    Use this when the user asks about a player who might not be on their roster
    (waiver-wire scouting, trade research, etc.).

    Args:
        query:    Substring of the player's full name (case-insensitive)
        position: Optional filter — "QB" / "RB" / "WR" / "TE" / "K" / "DEF"
        limit:    Max results to return (default 10, hard cap 25)
    """
    if not query or not query.strip():
        return "search_players requires a non-empty query."
    limit = max(1, min(25, limit))
    try:
        results = await pc.find_by_name(query, position=position, limit=limit)
    except Exception as e:
        return f"Player lookup failed: {e}"
    if not results:
        return f"No players found matching '{query}'" + (f" at {position}." if position else ".")
    return json.dumps(results, indent=2, ensure_ascii=False)


@mcp.tool()
async def get_player_stats(player_ids: list[str], weeks: int = 3, season: str | None = None) -> str:
    """
    Per-week stats for one or more players over the last `weeks` played weeks.
    The data backbone for start/sit reasoning.

    Args:
        player_ids: List of Sleeper player_ids (get from get_my_roster /
                    search_players output).
        weeks:      How many recently-played weeks to include (default 3, max 18).
        season:     Override season (e.g. "2025"). Defaults to current.
    """
    err = _config_error()
    if err:
        return err
    if not player_ids:
        return "get_player_stats requires at least one player_id."
    weeks = max(1, min(18, weeks))

    try:
        state = await sc.get_nfl_state()
        season = season or state.get("season")
        current_week = int(state.get("week") or 1)
        # "Played" weeks are those before the current one. Clamp to >=1.
        last_played = max(1, current_week - 1)
        target_weeks = list(range(max(1, last_played - weeks + 1), last_played + 1))
        if not target_weeks:
            return f"No completed weeks available yet (current week is {current_week})."

        stats_by_week: dict[int, dict] = {}
        for w in target_weeks:
            stats_by_week[w] = await sc.get_player_stats_for_week(season, w)

        out = []
        for pid in player_ids:
            info = await pc.resolve_player(pid)
            per_week = []
            for w in target_weeks:
                week_stats = stats_by_week[w].get(str(pid))
                per_week.append({"week": w, "stats": week_stats})
            out.append({"player": info, "weekly": per_week})
        return json.dumps(out, indent=2, ensure_ascii=False)
    except Exception as e:
        return f"Could not load player stats: {e}"


@mcp.tool()
async def get_player_projections(player_ids: list[str], week: int | None = None,
                                  season: str | None = None) -> str:
    """
    Per-player projected stats for an upcoming week. The primary signal for
    start/sit decisions: pts_ppr / pts_half_ppr / pts_std are the projected
    fantasy point totals; volume stats (pass_yd, rush_yd, rec, rec_tgt, etc.)
    help reason about ceiling vs floor.

    Source: Sleeper's /projections endpoint. Same data the Sleeper app uses;
    not officially documented, may change without notice.

    Args:
        player_ids: List of Sleeper player_ids
        week:       Week to project. Defaults to current NFL week (or 1 in off-season).
        season:     Season override (e.g. "2025"). Defaults to current.
    """
    if not player_ids:
        return "get_player_projections requires at least one player_id."

    try:
        state = await sc.get_nfl_state()
        season = season or state.get("season")
        if week is None:
            week = int(state.get("week") or 1)
            if week == 0:  # off-season — project the upcoming season's week 1
                week = 1
        projections = await sc.get_player_projections_for_week(season, week)
    except Exception as e:
        return f"Could not load projections: {e}"

    out = []
    for pid in player_ids:
        info = await pc.resolve_player(pid)
        proj = projections.get(str(pid))
        out.append({
            "player":     info,
            "week":       week,
            "season":     season,
            "projection": proj,  # None if Sleeper has no projection for this player/week
        })
    return json.dumps(out, indent=2, ensure_ascii=False)


@mcp.tool()
async def get_waiver_intel(limit: int = 25, league_id: str | None = None) -> str:
    """
    Waiver-wire intelligence combining three signals:

    1. Trending adds league-wide on Sleeper (default top 25).
    2. Which of those are actually AVAILABLE in the user's league
       (i.e. not on any roster).
    3. Recent transactions in their league for the current week.

    Use this on Tuesday/Wednesday before the waiver run.

    Args:
        limit:     How many trending players to consider (default 25, max 50).
        league_id: Which league. Omit to use the default league (if configured).
    """
    err = _config_error()
    if err:
        return err
    league_id = _resolve_league_id(league_id)
    if not league_id:
        return "No league_id given and no default league configured. Call list_my_leagues to find yours."
    limit = max(5, min(50, limit))

    try:
        trending = await sc.get_trending_players(kind="add", limit=limit)
        rosters = await sc.get_league_rosters(league_id)
        state = await sc.get_nfl_state()
        current_week = int(state.get("week") or 1)
        transactions = await sc.get_transactions(league_id, current_week)
    except Exception as e:
        return f"Could not load waiver intel: {e}"

    # Build a set of all rostered player_ids in the league
    rostered: set[str] = set()
    for r in rosters:
        for pid in (r.get("players") or []):
            if pid:
                rostered.add(str(pid))

    # Resolve trending players + tag availability
    trending_resolved = []
    for entry in trending:
        pid = str(entry.get("player_id"))
        info = await pc.resolve_player(pid)
        info["adds_24h"] = entry.get("count")
        info["available_in_my_league"] = pid not in rostered
        trending_resolved.append(info)

    available = [t for t in trending_resolved if t["available_in_my_league"]]

    # Resolve transaction player IDs to names
    managers = await _get_managers_cached(league_id)
    mgr_by_rid = {m["roster_id"]: m for m in managers}
    txn_summary = []
    for t in transactions:
        adds = t.get("adds") or {}
        drops = t.get("drops") or {}
        rids = t.get("roster_ids") or []
        txn_summary.append({
            "type":       t.get("type"),
            "status":     t.get("status"),
            "manager":    [mgr_by_rid.get(rid, {}).get("display_name") for rid in rids],
            "added":      [(await pc.resolve_player(str(pid)))["name"] for pid in adds.keys()],
            "dropped":    [(await pc.resolve_player(str(pid)))["name"] for pid in drops.keys()],
        })

    return json.dumps({
        "current_week":             current_week,
        "trending_top":             trending_resolved,
        "available_in_your_league": available,
        "recent_transactions":      txn_summary,
    }, indent=2, ensure_ascii=False)


# ── Entry point ────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    mcp.run()
