"""
main.py — Vercel entrypoint exposing sleeperMCP over Streamable HTTP.

Vercel's Python backend detection looks for an ASGI app named `app` in a
root-level main.py and routes ALL request paths to it with the original
path preserved. (A vercel.json rewrite to an /api function does NOT
preserve the path — that approach 404s.)

stateless_http=True: serverless instances come and go, so no MCP session
may be pinned to one instance — every request must stand alone.

MCP_PATH_SECRET: single-user auth. ChatGPT custom connectors don't support
static bearer tokens, so the endpoint lives at /<secret>/mcp; any other
path 404s. Without the env var (local dev) it falls back to plain /mcp.
"""
import os

from sleeper_server import mcp

_secret = (os.environ.get("MCP_PATH_SECRET") or "").strip()
_path = f"/{_secret}/mcp" if _secret else "/mcp"

app = mcp.http_app(path=_path, stateless_http=True)
