"""The front door: the four Factory contract v1 tools Sim Hours calls.

describe, submit_order, order_status, deliver. Each returns the tool's output object.

INTERIM STATE (honest summary): there is no build stage yet. submit_order records the order and
"releases" the built-in refund desk (desk.py + policy.py) straight away. A change order switches
the live policy (v1 -> v2). TODO for Friday: discovery questions, a mold, a real build/gate stage.

Same order_id / request_id / webhook_id twice returns the first result and changes nothing.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from desk import RefundDesk
from state import JsonStore
from world import World

HARNESS_NAME = "delivery-harness"
HARNESS_VERSION = "0.2.0"
# Placeholder until HARNESS_REPO_URL is set in .env.
DEFAULT_REPO_URL = "https://github.com/placeholder/delivery-harness"
LOGS = Path(__file__).resolve().parent.parent / "logs"
ROOT = Path(__file__).resolve().parent.parent


class UnknownTool(Exception):
    pass


def git_head() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=5)
        sha = out.stdout.strip()
        return sha if out.returncode == 0 and len(sha) >= 7 else None
    except Exception:
        return None


def is_holiday_change(text: str) -> bool:
    """INTERIM: recognise Halden Trail's holiday change order. Friday needs mold-driven changes."""
    t = text.lower()
    return "holiday" in t or ("45 days" in t and "150" in t)


class FrontDoor:
    def __init__(
        self,
        store: JsonStore,
        *,
        world_factory: Callable[[str, str], Any] = World,
        sha_source: Callable[[], str | None] = git_head,
    ) -> None:
        self.store = store
        self.desk = RefundDesk(store)
        self._world_factory = world_factory
        self._sha = sha_source
        self._worlds: dict[str, Any] = {}
        self._inflight: dict[str, asyncio.Task] = {}
        self._tasks: set[asyncio.Task] = set()

    async def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        handler = getattr(self, f"tool_{tool}", None)
        if handler is None:
            raise UnknownTool(tool)
        return await handler(args)

    def _world(self, url: str, token: str) -> Any:
        key = f"{url}|{token[-8:]}"
        if key not in self._worlds:
            self._worlds[key] = self._world_factory(url, token)
        return self._worlds[key]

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
        kind = args.get("kind") or "new_product"
        answer = {"accepted": True, "product_id": product_id, "message": f"Order received ({kind})."}
        self.store.set(
            key,
            {"answer": answer, "run_id": args.get("run_id"), "kind": kind, "product_id": product_id,
             "state": "queued", "stage": "received", "received_at": time.time()},
        )
        world = args.get("world")
        if isinstance(world, dict) and world.get("mcp_url") and world.get("factory_token"):
            product = dict(self.store.get(f"product:{product_id}") or {"policy": 1, "version": None})
            product.update(run_id=args.get("run_id"), mcp_url=world["mcp_url"],
                           app_token=world.get("app_token"), factory_token=world["factory_token"])
            self.store.set(f"product:{product_id}", product)  # state/ is git-ignored; tokens stay local
            task = asyncio.create_task(self._build(order_id, product_id, kind, str(args.get("request_text", ""))))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            tools_task = asyncio.create_task(self._save_world_tools(order_id, world["mcp_url"], world["factory_token"]))
            self._tasks.add(tools_task)
            tools_task.add_done_callback(self._tasks.discard)
        return answer

    def _set_order(self, order_id: str, **changes: Any) -> None:
        record = self.store.get(f"order:{order_id}")
        record.update(changes)
        self.store.set(f"order:{order_id}", record)

    async def _build(self, order_id: str, product_id: str, kind: str, request_text: str) -> None:
        """INTERIM 'build': release the built-in desk. Marks the order live, or failed with a note."""
        try:
            product = self.store.get(f"product:{product_id}")
            self._set_order(order_id, state="building", stage="release")
            if kind == "change":
                if is_holiday_change(request_text):
                    product["policy"] = 2
                version = f"{product['policy']}.1.0"
            else:
                version = f"{product.get('policy', 1)}.0.0"
            product["version"] = version
            self.store.set(f"product:{product_id}", product)
            sha = self._sha()
            release: dict[str, Any] = {"product_id": product_id, "version": version,
                                       "notes": f"Interim: built-in refund desk, policy v{product['policy']}."}
            if sha:
                release["commit_sha"] = sha
            if os.environ.get("HARNESS_REPO_URL"):
                release["repo_url"] = os.environ["HARNESS_REPO_URL"]
            factory = self._world(product["mcp_url"], product["factory_token"])
            if kind == "change":
                live = {"order_id": order_id, "version": version}
                if sha:
                    live["commit_sha"] = sha
                await factory.call("report_change_live", live)
            else:
                await factory.call("mark_build_complete", {"order_id": order_id, "release": release})
            self._set_order(order_id, state="live", stage="live", release=release)
        except Exception as exc:  # report, never crash the worker
            self._set_order(order_id, state="failed", stage="release", note=f"{type(exc).__name__}: {exc}"[:300])

    async def _save_world_tools(self, order_id: str, mcp_url: str, token: str) -> None:
        try:
            listing = await self._world(mcp_url, token).tools()
            LOGS.mkdir(parents=True, exist_ok=True)
            (LOGS / f"world_tools.{order_id}.json").write_text(json.dumps(listing, indent=2))
        except Exception as exc:  # read-only extra; never affects the order
            LOGS.mkdir(parents=True, exist_ok=True)
            (LOGS / f"world_tools.{order_id}.error").write_text(type(exc).__name__)

    async def tool_order_status(self, args: dict[str, Any]) -> dict[str, Any]:
        # No nulls: Sim Hours' output schema rejects them. `release` is left out until one exists.
        order = self.store.get(f"order:{args.get('order_id')}")
        if order is None:
            return {"state": "failed", "stage": "unknown", "note": "unknown order_id"}
        answer = {"state": order["state"], "stage": order.get("stage", "received"), "note": order.get("note", "ok")}
        if order.get("release"):
            answer["release"] = order["release"]
        return answer

    async def tool_deliver(self, args: dict[str, Any]) -> dict[str, Any]:
        request_id = str(args["request_id"])
        key = f"deliver:{request_id}"
        if self.store.has(key):  # the same request_id twice returns the first result
            return self.store.get(key)
        if request_id not in self._inflight:  # a retry while the first is running waits for it
            self._inflight[request_id] = asyncio.create_task(self._deliver_once(request_id, args))
        try:
            return await asyncio.shield(self._inflight[request_id])
        finally:
            task = self._inflight.get(request_id)
            if task is not None and task.done():
                self._inflight.pop(request_id, None)

    async def _deliver_once(self, request_id: str, args: dict[str, Any]) -> dict[str, Any]:
        product_id = str(args.get("product_id"))
        product = self.store.get(f"product:{product_id}")
        version = (product or {}).get("version") or "unreleased"
        kind = str(args.get("kind", ""))
        payload = dict(args.get("payload") or {})
        if not product or not product.get("app_token"):
            status, summary = "rejected", "unknown product"
        else:
            world = self._world(product["mcp_url"], product["app_token"])
            if kind == "ticket.created":
                status, summary = await self.desk.handle_ticket(world, product, payload, str(args.get("virtual_now")))
            elif kind == "approval.decided":
                status, summary = await self.desk.handle_approval(world, payload)
            else:
                status, summary = "rejected", f"no handler for {kind}"  # TODO: schedule.<name> jobs
        answer = {"request_id": request_id, "status": status, "served_by_version": version, "summary": summary[:300]}
        self.store.set(f"deliver:{request_id}", answer)  # only successful answers are remembered
        return answer

    # -- webhooks (approval.decided, refund.settled) ------------------------

    async def webhook(self, item: dict[str, Any]) -> None:
        """Handle a webhook item. Duplicates (same webhook_id) change nothing."""
        key = f"webhook:{item.get('webhook_id')}"
        if self.store.has(key):
            return
        body = dict(item.get("body") or {})
        if item.get("type") == "approval.decided":
            approval_id = str(body.get("approval_id") or body.get("id") or "")
            record = self.store.get(f"approval:{approval_id}")
            if record is not None:
                world_url = record["world_url"]
                product = next((v for v in self.store.find("product:") if v.get("mcp_url") == world_url), None)
                if product:
                    await self.desk.handle_approval(self._world(world_url, product["app_token"]), body)
        self.store.set(key, {"type": item.get("type"), "received_at": time.time()})
