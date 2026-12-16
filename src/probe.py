"""Read-only probe: connect to the Sim Hours relay and print its tools and their schemas.

It only calls ``tools/list``. It never reads the inbox, replies, or prints the relay key.
Run:  uv run python src/probe.py
"""

from __future__ import annotations

import asyncio
import json
import os

from dotenv import load_dotenv

DEFAULT_URL = "https://simhours.10academy.org/api/mcp/relay"


async def main() -> None:
    import httpx2  # the MCP SDK's HTTP client
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    load_dotenv()
    key = os.environ.get("SIMHOURS_RELAY_KEY", "").strip()
    url = os.environ.get("SIMHOURS_RELAY_URL", DEFAULT_URL).strip()
    if not key:
        raise SystemExit("Put SIMHOURS_RELAY_KEY in harness/.env first (see .env.example).")

    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=60) as http,
        Client(streamable_http_client(url, http_client=http)) as client,
    ):
        tools = await client.list_tools()
        for tool in tools.tools:
            print(f"\n=== {tool.name} ===")
            print(tool.description)
            print(json.dumps(tool.input_schema, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
