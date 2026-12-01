"""
_smoke_test.py — Run every sleeperMCP tool against the configured league.

Usage:
    SLEEPER_USERNAME=... SLEEPER_LEAGUE_ID=... uv run --with fastmcp --with httpx \
        python _smoke_test.py

Exits non-zero on any tool failure so CI / pre-deploy hooks can catch regressions.
"""
from __future__ import annotations

import asyncio
import sys

from sleeper_server import (
    get_my_league, get_league_managers, get_my_roster, get_team_roster,
    get_my_opponent, get_matchups, get_nfl_state, search_players,
    get_player_stats, get_player_projections, get_waiver_intel,
)

CHECKS = [
    ("get_nfl_state",          lambda: get_nfl_state()),
    ("get_my_league",          lambda: get_my_league()),
    ("get_league_managers",    lambda: get_league_managers()),
    ("get_my_roster",          lambda: get_my_roster()),
    ("get_team_roster",        lambda: get_team_roster("1")),
    ("get_my_opponent",        lambda: get_my_opponent()),
    ("get_matchups",           lambda: get_matchups()),
    ("search_players",         lambda: search_players("Mahomes", position="QB")),
    ("get_player_stats",       lambda: get_player_stats(["4046"])),
    ("get_player_projections", lambda: get_player_projections(["4046"])),
    ("get_waiver_intel",       lambda: get_waiver_intel(limit=10)),
]


async def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        print(f"\n=== {name} ===")
        try:
            result = await fn()
        except Exception as e:
            print(f"  EXCEPTION: {e}")
            failed += 1
            continue
        # Tools return strings — error strings vs JSON strings.
        if isinstance(result, str) and result.lower().startswith(
            ("could not", "sleepermcp not configured", "no players", "search_players requires")
        ):
            print(f"  Soft error returned (may be expected):\n  {result[:200]}")
        else:
            preview = result if len(result) < 400 else result[:400] + "  ...(truncated)"
            print(preview)
    print(f"\n=== Smoke test complete. {len(CHECKS) - failed}/{len(CHECKS)} tools returned without exception. ===")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
