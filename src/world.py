"""Client for the world's MCP tools (help desk, payments, team chat, build calls).

One open connection per World, shared by every call. Temporary failures (the help desk's 503,
timeouts, a dropped connection) are retried with a growing pause; permanent errors are not.
Money-moving calls take an idempotency key from ``idem_key`` so a retry can never pay twice.

The token is only ever sent in the Authorization header. It is not logged and not in repr().
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, Awaitable, Callable

TRANSIENT_CODES = {
    "service_unavailable",
    "unavailable",
    "temporarily_unavailable",
    "http_503",
    "timeout",
    "rate_limited",
    "too_many_requests",
}


class WorldError(Exception):
    def __init__(self, code: str, message: str = "", *, transient: bool = False) -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message
        self.transient = transient


def idem_key(*parts: object) -> str:
    """Same parts -> same key, always. e.g. idem_key("refund", ticket_id, line_id)."""
    raw = "|".join(str(p) for p in parts)
    return "hh-" + hashlib.sha256(raw.encode()).hexdigest()[:32]


def _is_transient(code: str, message: str) -> bool:
    lowered = f"{code} {message}".lower()
    return code in TRANSIENT_CODES or "503" in lowered or "unavailable" in lowered or "timed out" in lowered


def parse_result(result: Any) -> dict[str, Any]:
    """The tool's data object, or raise WorldError. Handles the {ok, data, error} envelope."""
    content = getattr(result, "structured_content", None)
    text = ""
    if not content:
        for block in getattr(result, "content", None) or []:
            text = getattr(block, "text", "") or ""
            if text:
                try:
                    content = json.loads(text)
                except json.JSONDecodeError:
                    content = None
                break
    # Layer 1: {"ok": true, "data": {...}} or {"ok": false, "error": {...}}.
    if isinstance(content, dict) and "ok" in content:
        if not content["ok"]:
            err = content.get("error") or {}
            code, message = str(err.get("code", "unknown")), str(err.get("message", ""))
            raise WorldError(code, message, transient=_is_transient(code, message))
        content = dict(content.get("data") or {})
    # Layer 2 (inside data, or on its own): {"status", "replayed", "response": {the real data}, "tool"}.
    if isinstance(content, dict) and "status" in content and "response" in content:
        if content["status"] == "ok":
            return dict(content["response"] or {})
        err = content.get("error")
        err = err if isinstance(err, dict) else {}
        response = content.get("response")
        inner = response.get("error") if isinstance(response, dict) else None  # e.g. {"error": "out_of_stock"}
        code = str(content.get("code") or err.get("code") or (inner if isinstance(inner, str) else None)
                   or content["status"])
        message = str(err.get("message") or content.get("message") or response or "")
        raise WorldError(code, message[:300], transient=_is_transient(code, f"{message} {content}"))
    if getattr(result, "is_error", False):
        raise WorldError("tool_error", text[:200], transient=_is_transient("tool_error", text))
    return dict(content or {})


class World:
    def __init__(
        self,
        mcp_url: str,
        token: str,
        *,
        client_factory: Callable[[], Awaitable[tuple[Any, AsyncExitStack]]] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_attempts: int = 5,
        log_path: Path | None = None,
    ) -> None:
        self.mcp_url = mcp_url
        self._token = token
        self._log_path = log_path  # every call and its answer, one JSON line each (no tokens)
        self._factory = client_factory or self._default_factory
        self._sleep = sleep
        self.max_attempts = max_attempts
        self._client: Any = None
        self._stack: AsyncExitStack | None = None
        self._lock = asyncio.Lock()

    def __repr__(self) -> str:
        return f"World({self.mcp_url!r})"

    async def _default_factory(self) -> tuple[Any, AsyncExitStack]:
        import httpx2  # the MCP SDK's HTTP client
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client

        stack = AsyncExitStack()
        http = await stack.enter_async_context(
            httpx2.AsyncClient(headers={"Authorization": f"Bearer {self._token}"}, timeout=60)
        )
        client = await stack.enter_async_context(Client(streamable_http_client(self.mcp_url, http_client=http)))
        return client, stack

    async def _ensure(self) -> Any:
        async with self._lock:
            if self._client is None:
                self._client, self._stack = await self._factory()
            return self._client

    async def _reset(self) -> None:
        async with self._lock:
            stack, self._client, self._stack = self._stack, None, None
        if stack is not None:
            try:
                await stack.aclose()
            except Exception:
                pass

    async def aclose(self) -> None:
        await self._reset()

    async def call(
        self,
        tool: str,
        args: dict[str, Any] | None = None,
        *,
        key: str | None = None,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        """Call one tool. ``key`` adds the idempotency_key. ``deadline`` is a time.monotonic() value."""
        payload = dict(args or {})
        if key is not None:
            payload["idempotency_key"] = key
        for attempt in range(self.max_attempts):
            try:
                client = await self._ensure()
                data = parse_result(await client.call_tool(tool, payload))
                self._record(tool, payload, ok=True, body=data)
                return data
            except WorldError as exc:
                self._record(tool, payload, ok=False, body={"code": exc.code, "message": exc.message})
                if not exc.transient:
                    raise
                failure: Exception = exc
            except Exception as exc:  # dropped connection, timeout: reconnect and retry
                await self._reset()
                failure = exc
            pause = min(0.5 * 2**attempt, 8.0) + random.uniform(0, 0.25)
            last = attempt == self.max_attempts - 1
            if last or (deadline is not None and time.monotonic() + pause >= deadline):
                if isinstance(failure, WorldError):
                    raise failure
                raise WorldError("unreachable", type(failure).__name__, transient=True) from failure
            await self._sleep(pause)
        raise WorldError("unreachable", "no attempts made", transient=True)  # pragma: no cover

    def _record(self, tool: str, args: dict[str, Any], *, ok: bool, body: Any) -> None:
        """Append one line to the world-call log. Never raises: logging must not break a call."""
        if self._log_path is None:
            return
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            line = {"ts": time.time(), "tool": tool, "args": args, "ok": ok, "body": json.dumps(body, default=str)[:2500]}
            with self._log_path.open("a") as handle:
                handle.write(json.dumps(line, default=str) + "\n")
        except Exception:
            pass

    async def tools(self) -> list[dict[str, Any]]:
        """Names, descriptions and input schemas of every tool this token may call."""
        client = await self._ensure()
        listing = await client.list_tools()
        return [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in listing.tools
        ]
