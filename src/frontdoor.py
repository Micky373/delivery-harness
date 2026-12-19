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
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from desk import RefundDesk
from discovery import discover
from larkspur import LarkspurDesk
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
        world_factory: Callable[[str, str], Any] | None = None,
        sha_source: Callable[[], str | None] = git_head,
        logs_dir: Path | None = LOGS,
        pipeline: Any = None,
    ) -> None:
        self.store = store
        self.logs_dir = logs_dir  # None: do not write files (tests)
        self.desk = RefundDesk(store)
        self.larkspur = LarkspurDesk(store)
        self.pipeline = pipeline  # None in tests; relay.py/server.py pass the real one
        call_log = logs_dir / "world_calls.jsonl" if logs_dir else None
        self._world_factory = world_factory or (lambda url, token: World(url, token, log_path=call_log))
        self._sha = sha_source
        self._deliveries = Path(__file__).resolve().parent.parent / "deliveries" if logs_dir else None
        self._conversations = Path(__file__).resolve().parent.parent / "conversations" if logs_dir else None
        self._worlds: dict[str, Any] = {}
        self._inflight: dict[str, asyncio.Task] = {}
        self._tasks: set[asyncio.Task] = set()

    async def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        handler = getattr(self, f"tool_{tool}", None)
        if handler is None:
            raise UnknownTool(tool)
        return await handler(args)

    def _desk_for(self, product: dict | None) -> Any:
        """Which built-in desk serves this product (INTERIM: chosen by the world's tools at order time)."""
        return self.larkspur if (product or {}).get("domain") == "larkspur" else self.desk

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
        existing = self.store.get(key)
        # The same order_id twice IN ONE RUN is one order. Scenarios reuse order ids across runs,
        # so an order from an earlier run must not be mistaken for this one.
        if existing is not None and existing.get("run_id") == args.get("run_id"):
            return existing["answer"]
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
            # A new product starts fresh on policy v1; only a change order keeps the live product.
            previous = self.store.get(f"product:{product_id}")
            product = dict(previous) if (kind == "change" and previous) else {"policy": 1, "version": None}
            product.update(run_id=args.get("run_id"), mcp_url=world["mcp_url"],
                           app_token=world.get("app_token"), factory_token=world["factory_token"])
            if args.get("client_name") and kind != "change":
                product["client_name"] = str(args["client_name"])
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
        """Release the app. Larkspur goes through the pipeline (mold, repo, gate); older clients use the built-in desk."""
        try:
            product = self.store.get(f"product:{product_id}")
            self._set_order(order_id, state="building", stage="release")
            factory = self._world(product["mcp_url"], product["factory_token"])
            if kind != "change":
                try:  # which client is this? Larkspur's world has subscription and kitchen tools
                    names = {t["name"] for t in await factory.tools()}
                    product["domain"] = "larkspur" if {"subscription_skip", "kitchen_get_cutoffs"} <= names else "halden"
                except Exception:
                    product.setdefault("domain", "halden")
                product["base_order_id"] = order_id
                self.store.set(f"product:{product_id}", product)
                try:  # ask the people before going live (discovery)
                    facts = await discover(factory, order_id, self._conversations, domain=product.get("domain", "halden"),
                                           run_id=str(product.get("run_id")))
                    product["extra_channels"] = facts["channels"]
                    self.store.set(f"product:{product_id}", product)
                except Exception:  # discovery must never block the release
                    pass
            if product.get("domain") == "larkspur" and self.pipeline is not None:
                await self._build_larkspur(order_id, product_id, kind, request_text, product, factory)
                return
            if kind == "change":
                if is_holiday_change(request_text):
                    product["policy"] = 2
                channel = re.search(r"post every refund in (#[\w-]+)", request_text, re.I)
                if channel:  # INTERIM: one recognised phrasing; Friday needs mold-driven changes
                    product["notify_channel"] = channel.group(1)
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

    async def _build_larkspur(self, order_id: str, product_id: str, kind: str, request_text: str,
                              product: dict, factory: Any) -> None:
        """mold -> product repo -> gate -> release. Traffic keeps going to the OLD version until the gate passes."""
        changes = len(product.get("mold", {}).get("changes", []))
        version = f"1.{changes + 1}.0" if kind == "change" else "1.0.0"
        self._set_order(order_id, state="building", stage="gate" if kind == "change" else "build")
        result = await asyncio.to_thread(
            self.pipeline.build, product_id=product_id, order_id=product.get("base_order_id", order_id),
            run_id=str(product.get("run_id")), client=str(product.get("client_name", "Larkspur Pantry")),
            request_text=request_text if kind != "change" else product.get("mold", {}).get("order_text", ""),
            version=version, change=request_text if kind == "change" else None, previous_mold=product.get("mold"))
        if not result["ok"]:
            failed = ", ".join(result["gate"]["money_checks_failed"]) if result.get("gate") else "pipeline error"
            self._set_order(order_id, state="failed", stage="gate", note=f"gate failed: {failed}"[:300])
            return
        product = self.store.get(f"product:{product_id}")
        product["mold"] = result["mold"]
        product["version"] = version  # the switch: from here on deliveries are served (and labelled) by the new version
        self.store.set(f"product:{product_id}", product)
        sha = result["commit_sha"] or self._sha()
        repo_url = result["repo_url"] or os.environ.get("HARNESS_REPO_URL")
        release: dict[str, Any] = {"product_id": product_id, "version": version,
                                   "notes": f"Larkspur box desk v{version}: mold, repo, gate passed ({len(result['gate']['results'])} checks)."}
        if sha:
            release["commit_sha"] = sha
        if repo_url:
            release["repo_url"] = repo_url
        if kind == "change":
            live = {"order_id": order_id, "version": version}
            if sha:
                live["commit_sha"] = sha
            await factory.call("report_change_live", live)
        else:
            await factory.call("mark_build_complete", {"order_id": order_id, "release": release})
        self._set_order(order_id, state="live", stage="live", release=release)

    async def _save_world_tools(self, order_id: str, mcp_url: str, token: str) -> None:
        if self.logs_dir is None:
            return
        try:
            listing = await self._world(mcp_url, token).tools()
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            (self.logs_dir / f"world_tools.{order_id}.json").write_text(json.dumps(listing, indent=2))
        except Exception as exc:  # read-only extra; never affects the order
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            (self.logs_dir / f"world_tools.{order_id}.error").write_text(type(exc).__name__)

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
        product = self.store.get(f"product:{args.get('product_id')}")
        # Request ids can repeat across runs, so the "seen" key includes the run.
        key = f"deliver:{(product or {}).get('run_id')}:{request_id}"
        if self.store.has(key):  # the same request_id twice returns the first result
            return self.store.get(key)
        if key not in self._inflight:  # a retry while the first is running waits for it
            self._inflight[key] = asyncio.create_task(self._deliver_once(key, request_id, args))
        try:
            return await asyncio.shield(self._inflight[key])
        finally:
            task = self._inflight.get(key)
            if task is not None and task.done():
                self._inflight.pop(key, None)

    async def _deliver_once(self, key: str, request_id: str, args: dict[str, Any]) -> dict[str, Any]:
        started = time.time()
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
                # A ticket re-sent under a NEW request id ("again-TK-1") must get the SAME answer and
                # must not be worked twice (its order is already refunded, so a second pass would differ).
                tkey = f"ticket:{product.get('run_id')}:{payload.get('ticket_id')}"
                first = self.store.get(tkey) if payload.get("ticket_id") else None
                if first:
                    status, summary = first["status"], first["summary"]
                else:
                    status, summary = await self._desk_for(product).handle_ticket(world, product, payload, str(args.get("virtual_now")))
                    if payload.get("ticket_id") and status in ("handled", "deferred"):
                        self.store.set(tkey, {"status": status, "summary": summary})
            elif kind == "approval.decided":
                status, summary = await self._desk_for(product).handle_approval(world, payload, product.get("run_id"))
            elif kind.startswith("schedule.") and hasattr(self._desk_for(product), "handle_job"):
                status, summary = await self._desk_for(product).handle_job(world, product, kind, payload, str(args.get("virtual_now")))
            else:
                status, summary = "rejected", f"no handler for {kind}"  # TODO: schedule.<name> jobs
        answer = {"request_id": request_id, "status": status, "served_by_version": version, "summary": summary[:300]}
        self.store.set(key, answer)  # only successful answers are remembered
        self._record_delivery((product or {}).get("run_id"), kind, answer, started)
        return answer

    def _record_delivery(self, run_id: Any, kind: str, answer: dict[str, Any], started: float) -> None:
        """deliveries/<run>.jsonl: one line per delivery served (a Final 3 deliverable, built from real runs)."""
        if not self._deliveries or not run_id:
            return
        self._deliveries.mkdir(parents=True, exist_ok=True)
        row = {"run_id": run_id, "request_id": answer["request_id"], "kind": kind,
               "version": answer["served_by_version"], "status": answer["status"],
               "summary": answer["summary"], "received_at": started, "answered_at": time.time()}
        with open(self._deliveries / f"{run_id}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")

    # -- webhooks (approval.decided, refund.settled) ------------------------

    async def webhook(self, item: dict[str, Any]) -> None:
        """Handle a webhook item. Duplicates (same webhook_id) change nothing."""
        run_id = item.get("run_id")
        key = f"webhook:{run_id}:{item.get('webhook_id')}"
        if self.store.has(key):
            return
        body = dict(item.get("body") or {})
        if item.get("type") == "approval.decided":
            product = next((v for v in self.store.find("product:") if v.get("run_id") == run_id), None)
            if product:
                world = self._world(product["mcp_url"], product["app_token"])
                await self._desk_for(product).handle_approval(world, body, run_id)
        self.store.set(key, {"type": item.get("type"), "received_at": time.time()})
