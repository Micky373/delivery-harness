"""Sandbox entrypoint: serves the front door over HTTP (MCP streamable HTTP) on $PORT.

Same four tools as the relay worker (describe, submit_order, order_status, deliver), same
FrontDoor code. The relay worker (relay.py) is for runs from a laptop; this is for the container.

Paths: MCP at /mcp, signed world webhooks at /webhook (POST), health at /healthz.
State and logs live under $SIMHOURS_WORKDIR (default ./state-sandbox).

KNOWN GAP (see CLAIMS.md): webhook signature checking and the exact webhook headers were written
from the contract description and have not been exercised against a real sandbox run.
"""

from __future__ import annotations

import hmac
import json
import os
from hashlib import sha256
from pathlib import Path
from typing import Any

import uvicorn
from mcp.server import MCPServer
from mcp_types import CallToolResult, TextContent, Tool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from frontdoor import FrontDoor, UnknownTool
from pipeline import default_pipeline
from state import JsonStore

TOOLS = {
    "describe": "Describe this harness.",
    "submit_order": "Take an order: build and release an app, or ship a change.",
    "order_status": "Where an order stands.",
    "deliver": "Serve one delivery (ticket, approval or scheduled job) with the released app.",
}
OPEN_SCHEMA = {"type": "object", "additionalProperties": True}


class FrontDoorServer(MCPServer):
    """An MCP server whose tools are the contract's four, answered by FrontDoor."""

    def __init__(self, door: FrontDoor) -> None:
        super().__init__(name="delivery-harness", version="0.3.0")
        self.door = door

    async def list_tools(self) -> list[Tool]:  # type: ignore[override]
        return [Tool(name=n, description=d, inputSchema=OPEN_SCHEMA) for n, d in TOOLS.items()]

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> CallToolResult:  # type: ignore[override]
        try:
            out = await self.door.call(name, arguments or {})
        except UnknownTool:
            return CallToolResult(content=[TextContent(type="text", text=f"unknown tool {name}")], isError=True)
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(out))], structuredContent=out)


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """HMAC-SHA256 of the raw body, hex, optionally prefixed 'sha256='. No secret configured: accept."""
    if not secret:
        return True
    if not header:
        return False
    expect = hmac.new(secret.encode(), body, sha256).hexdigest()
    return hmac.compare_digest(expect, header.removeprefix("sha256="))


def build_app(workdir: Path | None = None):
    workdir = workdir or Path(os.environ.get("SIMHOURS_WORKDIR", "state-sandbox"))
    workdir.mkdir(parents=True, exist_ok=True)
    store = JsonStore(workdir / "store.json")
    door = FrontDoor(store, pipeline=default_pipeline())
    server = FrontDoorServer(door)
    @server.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> Response:
        return JSONResponse({"ok": True})

    @server.custom_route("/webhook", methods=["POST"])
    async def webhook(request: Request) -> Response:
        raw = await request.body()
        run_id = request.headers.get("x-run-id") or request.query_params.get("run_id")
        product = next((p for p in store.find("product:") if p.get("run_id") == run_id), None) if run_id else None
        secret = (product or {}).get("webhook_secret", "")
        sig = request.headers.get("x-signature") or request.headers.get("x-simhours-signature")
        if not verify_signature(secret, raw, sig):
            return JSONResponse({"error": "bad signature"}, status_code=401)
        body = json.loads(raw or b"{}")
        item = {"run_id": run_id or body.get("run_id"), "webhook_id": body.get("id") or body.get("webhook_id"),
                "type": body.get("type"), "body": body}
        await door.webhook(item)
        return JSONResponse({"ok": True})

    return server.streamable_http_app()


def main() -> None:
    uvicorn.run(build_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))


if __name__ == "__main__":
    main()
