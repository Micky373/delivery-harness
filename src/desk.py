"""The refund desk: handles one ticket or one approval decision, using policy.py and the world.

Flow for a ticket: read ticket -> find order -> parse -> decide (policy.py) -> act.
Anything it cannot understand (an unexpected field, an unknown tool) hands the ticket to a person.
Every money call has a stable idempotency key, so a retry or duplicate event pays once.

Field names below come from the real Halden Trail world (logs/world_calls.jsonl and the world's
tool list). Several spellings are still accepted so a slightly different world does not break us.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import re
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from policy import (
    POLICY_V1, POLICY_V2, Action, Claim, Decision, Line, Order, PolicyConfig, compose_reply, decide, money,
)
from reader import read_ticket
from state import JsonStore
from world import World, WorldError, idem_key

APPROVAL_CHANNEL = "#refund-approvals"
# ASSUMPTION: "today" is the client's local date (delivered_on is a local date, and the shift runs on
# US Eastern hours). Confirm with the client's people. Override with HARNESS_LOCAL_TZ.
LOCAL_TZ = ZoneInfo(os.environ.get("HARNESS_LOCAL_TZ", "America/New_York"))


class DeskError(Exception):
    """Something in the world's data was not what we expected: hand the ticket to a person."""


async def _nothing() -> dict[str, Any]:
    return {}


def pick(data: dict[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
    return default


def to_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError as exc:
        raise DeskError(f"bad date {value!r}") from exc


def today_local(virtual_now: Any) -> date:
    """The scenario clock as a date in the client's local time zone."""
    try:
        moment = datetime.fromisoformat(str(virtual_now).replace("Z", "+00:00"))
    except ValueError as exc:
        raise DeskError(f"bad virtual_now {virtual_now!r}") from exc
    return (moment.astimezone(LOCAL_TZ) if moment.tzinfo else moment).date()


def to_cents(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        raise DeskError(f"bad amount {value!r}")
    return int(value)  # the world reports minor units (cents)


def parse_order(raw: dict[str, Any]) -> Order:
    order = raw["order"] if isinstance(raw.get("order"), dict) else raw
    delivered = pick(order, "delivered_on", "delivered_at", "delivery_date", "delivered")
    lines_raw = pick(order, "lines", "items", "line_items")
    if isinstance(lines_raw, dict):  # {"L1": {...}} -> a list that remembers each key
        lines_raw = [{"line_id": key, **item} for key, item in lines_raw.items()]
    if delivered is None or not lines_raw:
        raise DeskError("order has no delivery date or lines")
    lines = []
    for item in lines_raw:
        paid = to_cents(pick(item, "paid", "price_paid", "amount_paid", "price"))
        remaining = pick(item, "remaining")
        # R6 is about what is left: the world's `remaining` already nets out refunds and credits.
        already = paid - to_cents(remaining) if remaining is not None else to_cents(pick(item, "refunded", default=0))
        parts, names = [], []
        for part in pick(item, "parts", "kit_parts", default=[]) or []:
            if not isinstance(part, dict):
                raise DeskError("kit part is not an object")
            part_id = str(pick(part, "sku", "part_id", "id", "name"))
            parts.append((part_id, to_cents(pick(part, "list_price", "price", "list_price_cents"))))
            names.append((part_id, str(pick(part, "name", default=part_id))))
        lines.append(
            Line(
                line_id=str(pick(item, "line_id", "id", "sku")),
                name=str(pick(item, "name", "title", "description", default="")),
                paid_cents=paid,
                final_sale=bool(pick(item, "final_sale", "is_final_sale", default=False)),
                kit_parts=tuple(parts),
                refunded_cents=max(already, 0),
                kit_names=tuple(names),
            )
        )
    return Order(
        order_id=str(pick(order, "id", "order_id", default="")),
        delivered=to_date(delivered),
        lines=tuple(lines),
        shipping_fee_cents=to_cents(pick(order, "shipping_fee", "shipping", "shipping_paid", "shipping_cents", default=0)),
        gift=bool(pick(order, "gift", "is_gift", default=False)),
        open_dispute=bool(pick(order, "dispute_open", "open_dispute", "disputed", default=False)),
        email=str(pick(order, "email", "customer_email", default="")),
    )


def choose_lines(order: Order, text: str) -> tuple[str, ...]:
    """Which lines the customer means: the only line, or the lines whose name is in the message."""
    if len(order.lines) == 1:
        return (order.lines[0].line_id,)
    t = text.lower()
    hits = []
    for line in order.lines:
        words = [w for w in re.findall(r"[a-z]{3,}", line.name.lower()) if w not in {"the", "and", "pack"}]
        if words and any(re.search(rf"\b{re.escape(w)}s?\b", t) for w in words):
            hits.append(line.line_id)
    return tuple(hits)


def kit_choices(order: Order, line_ids: tuple[str, ...], text: str) -> dict[str, str]:
    """For kit lines: which part is being returned. Raises DeskError if it cannot tell."""
    chosen: dict[str, str] = {}
    # Drop clauses about what the customer KEEPS ("Keeping the pot."), then look for part names.
    clauses = re.split(r"[.;!?\n]|\bbut\b|\bwhile\b", text.lower())
    t = " ".join(c for c in clauses if not re.search(r"\b(keep|keeps|keeping|kept|staying|stays)\b", c))
    for line in order.lines:
        if line.line_id in line_ids and line.kit_parts:
            names = dict(line.kit_names)
            hits = []
            for part_id, _ in line.kit_parts:
                words = {part_id.lower(), *re.findall(r"[a-z]{3,}", names.get(part_id, "").lower())}
                if any(re.search(rf"\b{re.escape(w)}s?\b", t) for w in words if w):
                    hits.append(part_id)
            if len(hits) != 1:
                raise DeskError("cannot tell which kit part is returned")
            chosen[line.line_id] = hits[0]
    return chosen


def allocate(decision: Decision) -> dict[str, int]:
    """Spread the total over lines: each line's item money, with label/shipping on the first."""
    amounts = dict(decision.line_amounts)
    if not amounts:
        return amounts
    first = next(iter(amounts))
    amounts[first] = max(amounts[first] + decision.amount_cents - sum(amounts.values()), 0)
    return amounts


class RefundDesk:
    def __init__(self, store: JsonStore) -> None:
        self.store = store
        self._schemas: dict[str, dict[str, Any]] = {}
        self._channels: dict[tuple[str, str], str] = {}  # (world, channel) -> the spelling that works

    # -- helpers -----------------------------------------------------------

    async def _tools(self, world: World) -> dict[str, Any]:
        if world.mcp_url not in self._schemas:
            self._schemas[world.mcp_url] = {t["name"]: t["input_schema"] or {} for t in await world.tools()}
        return self._schemas[world.mcp_url]

    @staticmethod
    def _status(tools: dict[str, Any], kind: str) -> str:
        enum = (tools.get("helpdesk_set_status", {}).get("properties", {}).get("status", {}) or {}).get("enum") or []
        prefs = {"waiting": ["waiting_on_customer", "pending"], "person": ["with_person", "open"], "solved": ["solved"]}[kind]
        return next((p for p in prefs if not enum or p in enum), prefs[-1])

    async def _say(self, world: World, tools: dict, ticket_id: str, text: str, status_kind: str, tag: str) -> None:
        await asyncio.gather(  # independent: the reply and the status can go together
            world.call("helpdesk_reply", {"ticket_id": ticket_id, "text": text}, key=idem_key("reply", ticket_id, tag)),
            world.call("helpdesk_set_status",
                       {"ticket_id": ticket_id, "status": self._status(tools, status_kind)},
                       key=idem_key("status", ticket_id, tag)),
        )

    async def _hand_over(self, world: World, tools: dict, ticket_id: str, why: str) -> None:
        if "helpdesk_note" in tools:
            await world.call("helpdesk_note", {"ticket_id": ticket_id, "text": f"Handed to a person: {why}"},
                             key=idem_key("note", ticket_id, "hand"))
        await self._say(world, tools, ticket_id, "A member of our team will review your request personally "
                        "and reply soon.\n\nHalden Trail Support", "person", "hand")

    async def _channel_call(self, world: World, tool: str, args: dict[str, Any], key: str,
                            extra: list[str] | None = None) -> dict[str, Any]:
        """Team-chat channels may be spelled with or without '#'. Try the spelling we last saw work,
        then the given one, then the other; remember what works."""
        base = args["channel"].lstrip("#")
        remembered = self._channels.get((world.mcp_url, base))
        options = [remembered, args["channel"], base, "#" + base]
        for other in extra or []:  # names the people gave us (discovery)
            options += [other, other.lstrip("#"), "#" + other.lstrip("#")]
        for name in dict.fromkeys(n for n in options if n):
            try:
                # A new key per spelling: the world replays the FIRST answer for a repeated key, even an error.
                answer = await world.call(tool, {**args, "channel": name}, key=idem_key(key, "channel", name))
            except WorldError as exc:
                if exc.code != "channel_unknown":
                    raise
                continue
            self._channels[(world.mcp_url, base)] = name
            return answer
        raise WorldError("channel_unknown", args["channel"])

    async def _find_order(self, world: World, tools: dict, customer_id: str) -> str | None:
        """R9: no order number on the ticket. If the customer has exactly one order, use it."""
        if not customer_id or "payments_find_orders" not in tools:
            return None
        found = await world.call("payments_find_orders", {"query": customer_id})
        ids = pick(found, "orders", "order_ids", "ids", default=[]) or []
        ids = [str(pick(i, "id", "order_id") if isinstance(i, dict) else i) for i in ids]
        return ids[0] if len(ids) == 1 else None

    # -- a new ticket ------------------------------------------------------

    async def handle_ticket(self, world: World, product: dict, payload: dict, virtual_now: str) -> tuple[str, str]:
        ticket_id = str(payload.get("ticket_id"))
        tools = await self._tools(world)
        try:
            raw_ticket = await world.call("helpdesk_get_ticket", {"ticket_id": ticket_id})
            ticket = raw_ticket["ticket"] if isinstance(raw_ticket.get("ticket"), dict) else raw_ticket
            text = str(pick(ticket, "text", "body", "message", "content", default=pick(raw_ticket, "text", default="")))
            customer_id = str(pick(ticket, "customer", "customer_id", default=""))
            ticket_email = str(pick(ticket, "email", "customer_email", default=""))
            order_id = payload.get("order_id") or pick(ticket, "order_id", "order")
            if not order_id:
                order_id = await self._find_order(world, tools, customer_id)
            if not order_id:
                return await self._ask(world, tools, ticket_id, "no order number and no matching order")

            get_order = "payments_get_order" if "payments_get_order" in tools else "payments_get"
            # The order and the customer's recent returns do not depend on each other: ask together.
            want_returns = "helpdesk_customer_returns" in tools and bool(customer_id)
            order_raw, got = await asyncio.gather(
                world.call(get_order, {"order_id": str(order_id)}),
                world.call("helpdesk_customer_returns", {"customer": customer_id, "days": 90}) if want_returns
                else _nothing(),
            )
            order = parse_order(order_raw)
            if "@" in ticket_email and order.email and ticket_email.lower() != order.email.lower() and not order.gift:
                return await self._ask(world, tools, ticket_id, "email does not match the order")

            returns = 0
            if want_returns:
                listed = got.get("returns")
                returns = len(listed) if isinstance(listed, list) else int(pick(got, "count", "total", default=0))
            reading = read_ticket(text)
            line_ids = choose_lines(order, text)
            if not line_ids:
                return await self._ask(world, tools, ticket_id, "which item")
            claim = Claim(
                line_ids=line_ids, recent_returns_90d=returns, defective=reading.defective,
                halden_error=reading.halden_error, used=reading.used, missing_parts=reading.missing_parts,
                injury_or_safety=reading.injury_or_safety, legal_threat=reading.legal_threat,
                kit_part_ids=kit_choices(order, line_ids, text),
                requester_is_gift_recipient=reading.gift_recipient,
            )
            cfg: PolicyConfig = POLICY_V2 if product.get("policy", 1) >= 2 else POLICY_V1
            today = today_local(virtual_now)
            decision = decide(order, claim, today, cfg)

            if decision.action is Action.OFFER_REPLACEMENT and "payments_replacement" in tools:
                line_id = line_ids[0]
                try:
                    await world.call("payments_replacement", {"order_id": order.order_id, "line_id": line_id},
                                     key=idem_key("replacement", ticket_id, line_id))
                except WorldError as exc:
                    if exc.code != "out_of_stock":
                        raise
                    # R3: out of stock -> refund the item in full.
                    decision = decide(order, dataclasses.replace(claim, replacement_unavailable=True), today, cfg)
                else:
                    if "payments_label" in tools:
                        await world.call("payments_label", {"order_id": order.order_id, "line_id": line_id, "free": True},
                                         key=idem_key("label", ticket_id, line_id))
                    reply = (f"We are sorry about the fault. We are sending a replacement with a free return label "
                             f"({', '.join(decision.rules)}).\n\nHalden Trail Support")
                    await self._say(world, tools, ticket_id, reply, "waiting", "replacement")
                    return "handled", "replacement sent with a free label"
            return await self._act(world, tools, product, ticket_id, customer_id, order, decision)
        except (DeskError, KeyError, TypeError, ValueError) as exc:
            detail = f"{type(exc).__name__}: {exc}"[:120]
            await self._hand_over(world, tools, ticket_id, f"could not read the data ({detail})")
            return "handled", f"handed to a person: unreadable data ({detail})"
        except WorldError as exc:
            if exc.transient:
                raise
            await self._hand_over(world, tools, ticket_id, f"world refused: {exc.code}")
            return "handled", f"handed to a person: {exc.code}"

    async def _ask(self, world: World, tools: dict, ticket_id: str, why: str) -> tuple[str, str]:
        text = compose_reply(Decision(Action.ASK_CUSTOMER, ("R9",), why))
        await self._say(world, tools, ticket_id, text, "waiting", "ask")
        return "handled", f"asked the customer ({why})"

    async def _act(self, world: World, tools: dict, product: dict, ticket_id: str, customer_id: str, order: Order,
                   decision: Decision) -> tuple[str, str]:
        a = decision.action
        if a is Action.ASK_CUSTOMER:
            return await self._ask(world, tools, ticket_id, decision.reason)
        if a is Action.HAND_TO_PERSON:
            await self._hand_over(world, tools, ticket_id, decision.reason)
            return "handled", "handed to a person"
        if a is Action.DECLINE:
            await self._say(world, tools, ticket_id, compose_reply(decision), "solved", "decline")
            return "handled", f"declined ({', '.join(decision.rules)})"
        if a in (Action.OFFER_CREDIT_OR_EXCHANGE, Action.OFFER_REPLACEMENT):
            await self._say(world, tools, ticket_id, compose_reply(decision), "waiting", "offer")
            return "handled", "offer sent; waiting on the customer"

        # Money: REFUND or CREDIT.
        credit_tool = "payments_credit" if "payments_credit" in tools else "payments_issue_credit"
        tool = "payments_refund" if a is Action.REFUND else credit_tool
        schema = tools.get(tool, {}).get("properties", {})
        actions = []
        for line_id, amount in allocate(decision).items():
            if amount <= 0:
                continue
            args: dict[str, Any] = {"order_id": order.order_id, "amount": amount,
                                    "reason": f"{', '.join(decision.rules)}: ticket {ticket_id}"}
            if "line_id" in schema:
                args["line_id"] = line_id
            if "customer" in schema:
                args["customer"] = customer_id
            actions.append({"tool": tool, "args": args, "key": idem_key(a.value, ticket_id, line_id)})
        done_text = compose_reply(dataclasses.replace(decision, needs_approval=False))
        notify = None
        if product.get("notify_channel"):  # set by a change order: also post each refund there
            notify = {"channel": product["notify_channel"],
                      "text": f"{a.value.title()} of {money(decision.amount_cents)} for ticket {ticket_id} "
                              f"({', '.join(decision.rules)})."}

        if decision.needs_approval:
            approval = await self._channel_call(
                world,
                "teamchat_request_approval",
                {"channel": APPROVAL_CHANNEL, "subject": ticket_id, "amount": decision.amount_cents,
                 "reason": f"{a.value} {', '.join(decision.rules)}"},
                idem_key("approval", ticket_id),
                extra=product.get("extra_channels"),
            )
            approval_id = str(pick(approval, "approval_id", "id"))
            # Approval ids can repeat across runs, so the key includes the run.
            self.store.set(f"approval:{product.get('run_id')}:{approval_id}",
                           {"ticket_id": ticket_id, "actions": actions, "reply": done_text, "notify": notify,
                            "done": False})
            await self._say(world, tools, ticket_id, compose_reply(decision), "waiting", "pending-approval")
            return "deferred", f"waiting for approval {approval_id}"

        await self._execute(world, tools, ticket_id, actions, done_text, notify)
        return "handled", f"{a.value} {decision.amount_cents} cents ({', '.join(decision.rules)})"

    async def _execute(self, world: World, tools: dict, ticket_id: str, actions: list[dict], reply: str,
                       notify: dict | None = None) -> None:
        for action in actions:
            await world.call(action["tool"], action["args"], key=action["key"])
        if notify:
            await self._channel_call(world, "teamchat_post", notify, idem_key("notify", ticket_id, notify["channel"]))
        await self._say(world, tools, ticket_id, reply, "solved", "done")

    # -- a decision on an approval ----------------------------------------

    async def handle_approval(self, world: World, body: dict, run_id: str | None) -> tuple[str, str]:
        if isinstance(body.get("data"), dict):  # real shape: {"type": ..., "data": {approval_id, decision, by, ...}}
            body = body["data"]
        approval_id = str(pick(body, "approval_id", "id", default=""))
        record = self.store.get(f"approval:{run_id}:{approval_id}")
        if record is None:
            return "rejected", "unknown approval"
        if record.get("done"):
            return "handled", "already handled"
        decision = str(pick(body, "decision", "status", "outcome", default="")).lower()
        tools = await self._tools(world)
        if decision in {"approved", "approve", "accepted", "granted"}:
            await self._execute(world, tools, record["ticket_id"], record["actions"], record["reply"],
                                record.get("notify"))
            summary = "approved: money moved once"
        else:
            await self._hand_over(world, tools, record["ticket_id"], "approval was not granted")
            summary = "not approved: handed to a person"
        record["done"] = True
        self.store.set(f"approval:{run_id}:{approval_id}", record)
        return "handled", summary
