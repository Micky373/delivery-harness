"""The relay worker: connects out to Sim Hours and serves the front door.

Loop: endpoint_inbox_next -> endpoint_inbox_ack (at once) -> handle in the background ->
endpoint_reply. Run:  uv run python src/relay.py   (keep it running during checks and runs)

Every raw item is appended to logs/relay.jsonl with tokens, secrets and keys blanked out.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from frontdoor import FrontDoor, UnknownTool
from pipeline import default_pipeline
from state import JsonStore

ROOT = Path(__file__).resolve().parent.parent
LOG_FILE = ROOT / "logs" / "relay.jsonl"
DEFAULT_URL = "https://simhours.10academy.org/api/mcp/relay"
MAX_CONCURRENT = 32
SECRETISH = re.compile(r"token|secret|key|authorization|password", re.I)
KEY_PATTERN = re.compile(r"swrelay\.v1\.[A-Za-z0-9._-]+")

log = logging.getLogger("relay")


def redact(value: Any) -> Any:
    """Blank out anything that looks like a credential before it reaches a log file."""
    if isinstance(value, dict):
        return {k: "[REDACTED]" if SECRETISH.search(str(k)) else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return KEY_PATTERN.sub("[REDACTED]", value)
    return value


def log_event(event: str, payload: Any) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"ts": time.time(), "event": event, "data": redact(payload)}, default=str)
    with LOG_FILE.open("a") as handle:
        handle.write(line + "\n")


def unwrap(result: Any) -> dict[str, Any]:
    """The tool's output object, whether it came as structured content or as JSON text."""
    content = getattr(result, "structured_content", None)
    if not content:
        for block in getattr(result, "content", None) or []:
            text = getattr(block, "text", None)
            if text:
                try:
                    content = json.loads(text)
                except json.JSONDecodeError:
                    content = {"text": text}
                break
    content = dict(content or {})
    data = content.get("data")
    if isinstance(data, dict) and ("ok" in content or len(content) == 1):
        return data
    return content


CURRENT: dict[str, Any] = {"client": None}  # the live relay connection; replies always use it
FAST_TOOLS = {"describe", "submit_order", "order_status"}  # never queue behind ticket work


async def reply(client: Any, message_id: str, *, output: dict | None = None, error: dict | None = None) -> None:
    """Answer an item on the CURRENT connection, with a timeout and retries.

    A reply that hangs on a dead connection used to hold a worker slot forever (attempt 3: 188 unanswered).
    """
    args: dict[str, Any] = {"message_id": message_id}
    if error is not None:
        args["error"] = error
    else:
        args["output"] = output if output is not None else {}
    last: Exception | None = None
    for _ in range(5):
        live = CURRENT["client"] or client
        try:
            answer = unwrap(await asyncio.wait_for(live.call_tool("endpoint_reply", args), 12))
            log_event("reply", {"message_id": message_id, "args": args, "answer": answer})
            return
        except Exception as exc:  # dead or slow connection: wait for the reconnect, then try again
            last = exc
            await asyncio.sleep(1.0)
    log_event("reply_failed", {"message_id": message_id, "error": repr(last)})


async def handle(client: Any, door: FrontDoor, item: dict[str, Any], gate: asyncio.Semaphore) -> None:
    message_id = str(item["message_id"])
    kind = item.get("kind")
    tool = str(item.get("tool"))
    try:
        if kind in ("call", "health"):
            if tool in FAST_TOOLS:
                output = await asyncio.wait_for(door.call(tool, dict(item.get("args") or {})), 40)
            else:
                async with gate:  # the gate covers the work only, never the reply
                    output = await asyncio.wait_for(door.call(tool, dict(item.get("args") or {})), 40)
            await reply(client, message_id, output=output)
        elif kind == "webhook":
            async with gate:
                await asyncio.wait_for(door.webhook(item), 40)
            await reply(client, message_id, output={})
        elif kind == "probe":
            # TODO: confirm the exact probe shape against the contract check.
            await reply(client, message_id, output={"status": 200, "body": {"ok": True}})
        else:
            await reply(client, message_id, error={"code": "unknown_kind", "message": str(kind)})
    except UnknownTool as exc:
        await reply(client, message_id, error={"code": "unknown_tool", "message": str(exc)[:200]})
    except Exception as exc:  # never let one bad item stop the worker
        log.exception("handler failed for %s", message_id)
        log_event("handler_error", {"message_id": message_id, "error": repr(exc)})


_BACKOFF = {"delay": 1.0}


def reset_backoff() -> None:
    _BACKOFF["delay"] = 1.0


async def serve_once(url: str, key: str, door: FrontDoor) -> None:
    import httpx2  # the MCP SDK's HTTP client
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    gate = asyncio.Semaphore(MAX_CONCURRENT)
    tasks: set[asyncio.Task] = set()
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=60) as http,
        Client(streamable_http_client(url, http_client=http)) as client,
    ):
        CURRENT["client"] = client
        log.info("connected to the relay; waiting for items")
        while True:
            try:
                # short waits: a stalled relay call can swallow an item (lost change order, attempt 2)
                polled = unwrap(await asyncio.wait_for(client.call_tool("endpoint_inbox_next", {"wait_s": 5}), 30))
            except Exception as exc:  # retry on the same connection; do not tear it down
                if isinstance(exc, asyncio.TimeoutError) or "ReadTimeout" not in repr(exc):
                    raise  # a hung or broken connection: reconnect
                log_event("poll_timeout", {"error": repr(exc)})
                continue
            item = polled.get("item")
            reset_backoff()
            if not item:
                continue
            log_event("item", item)
            try:
                await asyncio.wait_for(client.call_tool("endpoint_inbox_ack", {"message_id": str(item["message_id"])}), 8)
            except Exception:  # the ack is a courtesy; the work and reply still go ahead
                pass
            task = asyncio.create_task(handle(client, door, item, gate))
            tasks.add(task)
            task.add_done_callback(tasks.discard)


async def main() -> None:
    load_dotenv()
    key = os.environ.get("SIMHOURS_RELAY_KEY", "").strip()
    url = os.environ.get("SIMHOURS_RELAY_URL", DEFAULT_URL).strip()
    if not key:
        raise SystemExit("Put SIMHOURS_RELAY_KEY in harness/.env first (see .env.example).")
    door = FrontDoor(JsonStore(ROOT / "state" / "store.json"), pipeline=default_pipeline())
    while True:
        try:
            await serve_once(url, key, door)
        except Exception as exc:  # reconnect with a growing pause
            log.warning("relay connection lost: %s", type(exc).__name__)
            log_event("disconnect", {"error": repr(exc)})
            await asyncio.sleep(_BACKOFF["delay"])
            _BACKOFF["delay"] = min(_BACKOFF["delay"] * 2, 2.0)  # items expire in ~10 s: reconnect fast, never wait 30 s
        else:
            reset_backoff()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
