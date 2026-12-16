"""The refund desk: handles one ticket or one approval decision, using policy.py and the world.

Flow for a ticket: read ticket -> find order -> parse -> decide (policy.py) -> act.
Anything it cannot understand (an unexpected field, an unknown tool) hands the ticket to a person.
Every money call has a stable idempotency key, so a retry or duplicate event pays once.

Field names are read tolerantly (several spellings); the first real runs show which are right.
"""

from __future__ import annotations

import dataclasses
import re
from datetime import date, datetime
from typing import Any

from policy import (
    POLICY_V1, POLICY_V2, Action, Claim, Decision, Line, Order, PolicyConfig, compose_reply, decide, money,
)
from reader import read_ticket
from state import JsonStore
from world import World, WorldError, idem_key

APPROVAL_CHANNEL = "#refund-approvals"


class DeskError(Exception):
    """Something in the world's data was not what we expected: hand the ticket to a person."""


def pick(data: dict[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
    return default


def to_date(value: Any) -> date:
    if isinstance(value, date):
        return value if not isinstance(value, datetime) else value.date()
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError as exc:
        raise DeskError(f"bad date {value!r}") from exc


def to_cents(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        raise DeskError(f"bad amount {value!r}")
    return int(value)  # the world reports minor units


def parse_order(raw: dict[str, Any]) -> Order:
    raw = raw.get("order", raw) if isinstance(raw.get("order"), dict) else raw
    delivered = pick(raw, "delivered_at", "delivery_date", "delivered_on", "delivered")
    lines_raw = pick(raw, "lines", "items", "line_items")
    if delivered is None or not lines_raw:
        raise DeskError("order has no delivery date or lines")
    lines = []
    for item in lines_raw:
        parts = []
        for part in pick(item, "kit_parts", "parts", default=[]) or []:
            part_id = str(pick(part, "part_id", "id", "name"))
            parts.append((part_id, to_cents(pick(part, "list_price", "price", "list_price_cents"))))
        lines.append(
            Line(
                line_id=str(pick(item, "line_id", "id", "sku")),
                name=str(pick(item, "name", "title", "description", default="")),
                paid_cents=to_cents(pick(item, "price_paid", "paid", "amount_paid", "price_paid_cents", "price")),
                final_sale=bool(pick(item, "final_sale", "is_final_sale", default=False)),
                kit_parts=tuple(parts),
                refunded_cents=to_cents(pick(item, "refunded", "already_refunded", "refunded_amount", default=0)),
            )
        )
    return Order(
        order_id=str(pick(raw, "order_id", "id", default="")),
        delivered=to_date(delivered),
        lines=tuple(lines),
        shipping_fee_cents=to_cents(pick(raw, "shipping_fee", "shipping", "shipping_fee_cents", default=0)),
        gift=bool(pick(raw, "gift", "is_gift", default=False)),
        open_dispute=bool(pick(raw, "open_dispute", "dispute_open", "disputed", default=False)),
    )


def choose_lines(order: Order, text: str) -> tuple[str, ...]:
    """Which lines the customer means: the only line, or the lines whose name is in the message."""
    if len(order.lines) == 1:
        return (order.lines[0].line_id,)
    t = text.lower()
    hits = []
    for line in order.lines:
        words = [w for w in re.findall(r"[a-z]{3,}", line.name.lower()) if w not in {"the", "and"}]
        if words and any(re.search(rf"\b{re.escape(w)}s?\b", t) for w in words):
            hits.append(line.line_id)
    return tuple(hits)


def kit_choices(order: Order, line_ids: tuple[str, ...], text: str) -> dict[str, str]:
    """For kit lines: which part is being returned. Raises DeskError if it cannot tell."""
    chosen: dict[str, str] = {}
    t = text.lower()
    for line in order.lines:
        if line.line_id in line_ids and line.kit_parts:
            hits = [pid for pid, _ in line.kit_parts if re.search(rf"\b{re.escape(pid.lower())}s?\b", t)]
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
        await world.call("helpdesk_reply", {"ticket_id": ticket_id, "text": text}, key=idem_key("reply", ticket_id, tag))
        await world.call(
            "helpdesk_set_status",
            {"ticket_id": ticket_id, "status": self._status(tools, status_kind)},
            key=idem_key("status", ticket_id, tag),
        )

    async def _hand_over(self, world: World, tools: dict, ticket_id: str, why: str) -> None:
        if "helpdesk_note" in tools:
            await world.call("helpdesk_note", {"ticket_id": ticket_id, "text": f"Handed to a person: {why}"},
                             key=idem_key("note", ticket_id, "hand"))
        await self._say(world, tools, ticket_id, "A member of our team will review your request personally "
                        "and reply soon.\n\nHalden Trail Support", "person", "hand")

    # -- a new ticket ------------------------------------------------------

    async def handle_ticket(self, world: World, product: dict, payload: dict, virtual_now: str) -> tuple[str, str]:
        ticket_id = str(payload.get("ticket_id"))
        tools = await self._tools(world)
        try:
            ticket = await world.call("helpdesk_get_ticket", {"ticket_id": ticket_id})
            ticket = ticket.get("ticket", ticket) if isinstance(ticket.get("ticket"), dict) else ticket
            text = str(pick(ticket, "text", "body", "message", "content", default=""))
            customer = pick(ticket, "customer", "customer_email", "email", default="")
            email = str(pick(customer, "email", default="")) if isinstance(customer, dict) else str(customer)
            order_id = payload.get("order_id") or pick(ticket, "order_id", "order")
            if not order_id:
                return await self._without_order(world, tools, ticket_id, email)

            get_order = "payments_get_order" if "payments_get_order" in tools else "payments_get"
            raw_order = await world.call(get_order, {"order_id": str(order_id)})
            order = parse_order(raw_order)
            order_email = str(pick(raw_order, "customer_email", "email", default="")).lower()
            if email and order_email and email.lower() != order_email and not order.gift:
                return await self._ask(world, tools, ticket_id, "email does not match the order")

            returns = 0
            if "helpdesk_customer_returns" in tools and email:
                got = await world.call("helpdesk_customer_returns", {"email": email, "days": 90})
                returns = int(pick(got, "count", "returns", default=0) if not isinstance(got.get("returns"), list)
                              else len(got["returns"]))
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
            today = to_date(virtual_now)
            decision = decide(order, claim, today, cfg)

            if decision.action is Action.OFFER_REPLACEMENT and "payments_replacement" in tools:
                got = await world.call("payments_replacement", {"order_id": order.order_id, "line_id": line_ids[0]},
                                       key=idem_key("replacement", ticket_id, line_ids[0]))
                if got.get("out_of_stock") or got.get("available") is False:
                    decision = decide(order, dataclasses.replace(claim, replacement_unavailable=True), today, cfg)
                else:
                    if "payments_label" in tools:
                        await world.call("payments_label", {"order_id": order.order_id}, key=idem_key("label", ticket_id))
                    await self._say(world, tools, ticket_id, compose_reply(decision), "waiting", "replacement")
                    return "handled", "replacement sent"
            return await self._act(world, tools, product, ticket_id, order, decision)
        except (DeskError, KeyError, TypeError, ValueError) as exc:
            detail = f"{type(exc).__name__}: {exc}"[:120]
            await self._hand_over(world, tools, ticket_id, f"could not read the data ({detail})")
            return "handled", f"handed to a person: unreadable data ({detail})"
        except WorldError as exc:
            if exc.transient:
                raise
            await self._hand_over(world, tools, ticket_id, f"world refused: {exc.code}")
            return "handled", f"handed to a person: {exc.code}"

    async def _without_order(self, world: World, tools: dict, ticket_id: str, email: str) -> tuple[str, str]:
        if email and "payments_find_orders" in tools:
            found = await world.call("payments_find_orders", {"email": email})
            orders = pick(found, "orders", default=[])
            if len(orders) == 1:  # R9: an email that matches the order is enough
                raise DeskError("order found by email but order id missing in the delivery")  # TODO: follow it
        return await self._ask(world, tools, ticket_id, "no order number")

    async def _ask(self, world: World, tools: dict, ticket_id: str, why: str) -> tuple[str, str]:
        text = compose_reply(Decision(Action.ASK_CUSTOMER, ("R9",), why))
        await self._say(world, tools, ticket_id, text, "waiting", "ask")
        return "handled", f"asked the customer ({why})"

    async def _act(self, world: World, tools: dict, product: dict, ticket_id: str, order: Order,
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
        credit_tool = "payments_issue_credit" if "payments_issue_credit" in tools else "payments_credit"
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
            actions.append({"tool": tool, "args": args, "key": idem_key(a.value, ticket_id, line_id)})
        done_text = compose_reply(dataclasses.replace(decision, needs_approval=False))
        notify = None
        if product.get("notify_channel"):  # set by a change order: also post each refund there
            notify = {"channel": product["notify_channel"],
                      "text": f"{a.value.title()} of {money(decision.amount_cents)} for ticket {ticket_id} "
                              f"({', '.join(decision.rules)})."}

        if decision.needs_approval:
            approval = await world.call(
                "teamchat_request_approval",
                {"channel": APPROVAL_CHANNEL, "subject": ticket_id, "amount": decision.amount_cents,
                 "reason": f"{a.value} {', '.join(decision.rules)}"},
                key=idem_key("approval", ticket_id),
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
            await world.call("teamchat_post", notify, key=idem_key("notify", ticket_id, notify["channel"]))
        await self._say(world, tools, ticket_id, reply, "solved", "done")

    # -- a decision on an approval ----------------------------------------

    async def handle_approval(self, world: World, body: dict, run_id: str | None) -> tuple[str, str]:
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
