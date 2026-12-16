"""The front door: the four Factory contract v1 tools Sim Hours calls.

describe, submit_order, order_status, deliver. Each returns the tool's output object.

STATUS: describe and order_status are real. submit_order and deliver are STUBS: they
record the request and answer with a schema-valid reply, but build nothing and decide nothing.
Every stub is marked TODO. What they already do correctly: the same order_id / request_id /
webhook_id twice returns the first result and changes nothing.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

from state import JsonStore
from world import World

LOGS = Path(__file__).resolve().parent.parent / "logs"

HARNESS_NAME = "delivery-harness"
HARNESS_VERSION = "0.1.0"
# Placeholder until the real repository exists. Set HARNESS_REPO_URL in .env.
DEFAULT_REPO_URL = "https://github.com/placeholder/delivery-harness"


class UnknownTool(Exception):
    pass


class FrontDoor:
    def __init__(self, store: JsonStore) -> None:
        self.store = store

    async def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        handler = getattr(self, f"tool_{tool}", None)
        if handler is None:
            raise UnknownTool(tool)
        return await handler(args)

    # -- contract tools --------------------------------------------------

    async def tool_describe(self, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "contract_version": "1",
            "name": HARNESS_NAME,
            "version": HARNESS_VERSION,
            "repo_url": os.environ.get("HARNESS_REPO_URL", DEFAULT_REPO_URL),
            "harnesses": [],  # TODO: list the coding harnesses once routing exists
            "models": [],  # TODO: list the models once routing exists
        }

    async def tool_submit_order(self, args: dict[str, Any]) -> dict[str, Any]:
        order_id = str(args["order_id"])
        key = f"order:{order_id}"
        if self.store.has(key):  # same order_id twice is one order
            return self.store.get(key)["answer"]
        product_id = args.get("product_id") or f"prod-{order_id}"
        answer = {
            "accepted": True,
            "product_id": product_id,
            "message": "Order received (stub: nothing is built yet).",
        }
        # Keep only what we need. Never store the world tokens here.
        self.store.set(
            key,
            {
                "answer": answer,
                "run_id": args.get("run_id"),
                "kind": args.get("kind"),
                "product_id": product_id,
                "state": "queued",  # TODO: discovering, building, testing, deploying, live
                "received_at": time.time(),
            },
        )
        world = args.get("world")
        if isinstance(world, dict) and world.get("mcp_url") and world.get("factory_token"):
            # Read-only: save the world's tool names and schemas so we can write typed wrappers.
            asyncio.create_task(self._save_world_tools(order_id, world["mcp_url"], world["factory_token"]))
        return answer

    async def _save_world_tools(self, order_id: str, mcp_url: str, token: str) -> None:
        world = World(mcp_url, token)
        try:
            listing = await world.tools()
            LOGS.mkdir(parents=True, exist_ok=True)
            (LOGS / f"world_tools.{order_id}.json").write_text(json.dumps(listing, indent=2))
        except Exception as exc:  # never let this affect the order
            LOGS.mkdir(parents=True, exist_ok=True)
            (LOGS / f"world_tools.{order_id}.error").write_text(type(exc).__name__)
        finally:
            await world.aclose()

    async def tool_order_status(self, args: dict[str, Any]) -> dict[str, Any]:
        # No nulls: Sim Hours' output schema rejects them. `release` is left out until one exists.
        order = self.store.get(f"order:{args.get('order_id')}")
        if order is None:
            return {"state": "failed", "stage": "unknown", "note": "unknown order_id"}
        answer = {"state": order["state"], "stage": order.get("stage", "received"), "note": "stub"}
        if order.get("release"):
            answer["release"] = order["release"]
        return answer

    async def tool_deliver(self, args: dict[str, Any]) -> dict[str, Any]:
        request_id = str(args["request_id"])
        key = f"deliver:{request_id}"
        if self.store.has(key):  # the same request_id twice returns the first result
            return self.store.get(key)
        answer = {
            "request_id": request_id,
            "status": "rejected",  # TODO: route to the live version and return handled/deferred
            "served_by_version": "stub-0",
            "summary": "Stub: no app is live yet.",
        }
        self.store.set(key, answer)
        return answer

    # -- webhooks (e.g. approval.decided) ---------------------------------

    async def webhook(self, item: dict[str, Any]) -> None:
        """Handle a webhook item. Duplicates (same webhook_id) change nothing."""
        key = f"webhook:{item.get('webhook_id')}"
        if self.store.has(key):
            return
        self.store.set(key, {"type": item.get("type"), "received_at": time.time()})
        # TODO: pass the event to the live product version.
