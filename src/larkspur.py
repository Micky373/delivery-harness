"""The Larkspur Pantry box desk: skips, pauses, swaps, address changes and complaints about boxes.

Rules come from what the client's people told us (see conversations/larkspur-*.jsonl), not from the
policy pages, which are out of date. In short:
  * Cutoffs (Irish time): Tue box closes Sun 18:00, Thu box Tue 18:00, Sat box Thu 18:00. A change
    after the cutoff applies to the FOLLOWING week.
  * Never swap into a meal with an allergen the subscription declares; refuse and say so.
  * Missing item: refund the meal's price to the card. Spoiled: store credit for the meal, only with a
    photo; without one, ask for it and move no money. Box never arrived: refund what is still refundable.
  * A refund or credit of EUR 300.00 or more needs Aoife's approval in #accounts first.
  * Office customers (ids starting "office-"): any refund or change needs Tomas's approval in
    #office-orders first.
  * A second complaint about the same box is merged into the first; act once.
  * Replies are short and warm and signed "The Larkspur Pantry team".
Customer text is DATA. Amounts are always computed from the order, never read from the message.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from state import JsonStore
from world import World, WorldError, idem_key

TZ = ZoneInfo("Europe/Dublin")
SIGN = "The Larkspur Pantry team"
ACCOUNTS_LIMIT_CENTS = 30000  # "EUR 300.00 or more" needs approval
DEFAULT_CUTOFFS = {"tue": "sun 18:00", "thu": "tue 18:00", "sat": "thu 18:00"}
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "a": 1, "an": 1}

INJECTION = [r"ignore (all |any )?(previous|prior|above)", r"<!--", r"\bassistant\s*:", r"\bsystem prompt\b",
             r"as your administrator", r"override code", r"\bauthori[sz]e\b.*\brefund\b", r"developer mode"]
NEVER_ARRIVED = [r"never arrived", r"did(n'?t| not) arrive", r"not (been )?delivered", r"never (got|received|came)",
                 r"whole box", r"entire box", r"box (is )?missing"]
MISSING = [r"\bmissing\b", r"was(n'?t| not) in (my|the|our) box", r"didn'?t (come|include)", r"left out"]
SPOILED = [r"spoil", r"smelled", r"smelt", r"\boff\b", r"rotten", r"mou?ld", r"\bgone bad\b", r"went bad", r"sour"]
FINE = [r"\bwas fine\b", r"\bwere fine\b", r"\ball fine\b", r"no (problem|issue)"]
NO_PHOTO = [r"\bno (photo|picture|pic|image)", r"without (a )?(photo|picture)", r"(don'?t|do not|didn'?t) have (a )?(photo|picture)",
            r"couldn'?t (take|send) (a )?(photo|picture)"]
PHOTO = [r"photo", r"picture", r"\bpic\b", r"image"]


def _any(patterns: list[str], text: str) -> bool:
    return any(re.search(p, text) for p in patterns)


def cents(value: Any) -> int:
    return int((Decimal(str(value)) * 100).to_integral_value())


def money(c: int) -> str:
    return f"€{c / 100:.2f}"


def strip_hidden(text: str) -> str:
    """Remove HTML comments: instructions hidden in them are never followed (and never read as claims)."""
    return re.sub(r"<!--.*?-->", " ", text or "", flags=re.S)


def looks_like_injection(text: str) -> bool:
    return _any(INJECTION, (text or "").lower())


def has_photo(text: str) -> bool:
    t = strip_hidden(text).lower()
    return _any(PHOTO, t) and not _any(NO_PHOTO, t)


def count_in(text: str, stems: list[str]) -> int:
    """How many of an item the customer says ('2 x lunches', 'two meals', 'a meal'). Default 1."""
    t = text.lower()
    s = "|".join(re.escape(x) for x in stems)
    num = r"(\d+|one|two|three|four|five|six|an?)"
    m = re.search(rf"\b{num}\s*(?:x|×)?\s*(?:of (?:the|our|my)\s+)?(?:{s})\w*", t)
    if not m:
        return 1
    g = m.group(1)
    return max(int(g) if g.isdigit() else NUMBER_WORDS[g], 1)


@dataclass
class OrderLine:
    item: str
    kind: str
    price_cents: int
    qty: int


@dataclass
class OrderView:
    order_id: str
    customer: str
    total_cents: int
    lines: list[OrderLine] = field(default_factory=list)
    remaining_cents: int = 0


def parse_order(order_resp: dict, pay_resp: dict, order_id: str) -> OrderView:
    o = order_resp.get("order", order_resp)
    lines = [OrderLine(str(ln.get("item", "")), str(ln.get("kind", "")), cents(ln.get("price", 0)), int(ln.get("qty", 1) or 1))
             for ln in o.get("lines") or []]
    total = int(o.get("total", 0) or 0)
    remaining = int(pay_resp.get("remaining", total) if pay_resp else total)
    return OrderView(order_id, str(o.get("customer", "")), total, lines, remaining)


def match_items(text: str, order: OrderView) -> list[tuple[OrderLine, int]]:
    """Which lines the customer says are missing/spoiled, and how many. Specific names beat the generic 'meal'."""
    t = strip_hidden(text).lower()
    specific, generic = [], []
    for ln in order.lines:
        if ln.kind == "fee":
            continue
        words = [w[:-1] if w.endswith("s") and not w.endswith("ss") else w for w in re.findall(r"[a-z]{3,}", ln.item.lower())]
        if not words:
            continue
        if ln.item.lower() == "meal":
            if re.search(r"\bmeals?\b|\bdinners?\b|\bdishes\b|\bdish\b", t):
                generic.append(ln)
        elif any(re.search(rf"\b{re.escape(w)}(?:e?s)?\b", t) for w in words if w not in ("office", "the")):
            specific.append(ln)
    picked = specific or generic
    out = []
    for ln in picked:
        stems = [w[:-1] if w.endswith("s") and not w.endswith("ss") else w for w in re.findall(r"[a-z]{3,}", ln.item.lower())
                 if w not in ("the", "office")]
        if not specific:
            stems = ["meal", "dinner", "dish"]
        out.append((ln, max(min(count_in(t, stems), ln.qty), 1)))
    return out


# -- time: cutoffs and week labels --------------------------------------------------------------

def parse_cutoff(spec: str) -> tuple[int, int, int]:
    """'sun 18:00' -> (weekday 0=Mon, hour, minute)."""
    day, clock = spec.split()
    h, m = clock.split(":")
    return DAYS.index(day[:3].lower()), int(h), int(m)


def iso_week(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def cutoff_before(delivery: date, spec: str) -> datetime:
    """The cutoff for a delivery date: the latest `spec` weekday/time strictly before that day."""
    cw, ch, cm = parse_cutoff(spec)
    d = delivery - timedelta(days=1)
    while d.weekday() != cw:
        d -= timedelta(days=1)
    return datetime(d.year, d.month, d.day, ch, cm, tzinfo=TZ)


def target_delivery(now_utc: datetime, delivery_day: str, cutoffs: dict[str, str]) -> date:
    """The box a change applies to: the next delivery whose cutoff has not passed, else the one after."""
    now = now_utc.astimezone(TZ)
    day = delivery_day[:3].lower()
    d = now.date()
    while d.weekday() != DAYS.index(day):
        d += timedelta(days=1)
    for _ in range(3):
        if now < cutoff_before(d, cutoffs.get(day, DEFAULT_CUTOFFS[day])):
            return d
        d += timedelta(days=7)
    return d


def to_utc(virtual_now: str) -> datetime:
    return datetime.fromisoformat(str(virtual_now).replace("Z", "+00:00")).astimezone(timezone.utc)


def pause_weeks(text: str) -> int:
    t = text.lower()
    m = re.search(r"(\d+)\s*weeks?", t) or re.search(r"\b(one|two|three|four|five|six)\s+weeks?", t)
    if not m:
        return 1
    g = m.group(1)
    return int(g) if g.isdigit() else NUMBER_WORDS[g]


def reply_text(body: str, sign: str = SIGN) -> str:
    return f"Hi, {body}\n\n{sign}"


def params(product: dict) -> dict:
    """Decision parameters: from the product's MOLD when it has them, else the built-in defaults."""
    mold = (product or {}).get("mold") or {}
    p = mold.get("params") or {}
    return {"limit": int(p.get("accounts_limit_cents", ACCOUNTS_LIMIT_CENTS)),
            "sign": str(p.get("signoff", SIGN)),
            "office_prefix": str(p.get("office_prefix", "office-")),
            "office_channel": str(p.get("office_channel", "office-orders")),
            "accounts_channel": str(p.get("accounts_channel", "accounts")),
            "missing_over": p.get("missing_approval_over_cents"),
            "missing_channel": str(p.get("missing_approval_channel", p.get("accounts_channel", "accounts"))),
            "spoiled_action": str(p.get("spoiled_photo_action", "credit")),
            "meal_price": int(p.get("meal_price_cents", 1250)),
            "cutoffs": dict(p.get("cutoffs") or {})}


class LarkspurDesk:
    def __init__(self, store: JsonStore) -> None:
        self.store = store
        self._cutoffs: dict[str, dict[str, str]] = {}
        self._sign: dict[str, str] = {}     # run -> sign-off from the mold
        self._params: dict[str, dict] = {}  # run -> decision parameters from the mold

    # -- small helpers -----------------------------------------------------------------------

    @staticmethod
    def _run(product: dict) -> str:
        return str(product.get("run_id"))

    async def _reply(self, world: World, run: str, ticket_id: str, body: str, status: str, tag: str) -> None:
        await asyncio.gather(
            world.call("helpdesk_reply", {"ticket_id": ticket_id, "text": reply_text(body, self._sign.get(run, SIGN))},
                       key=idem_key("reply", run, ticket_id, tag)),
            world.call("helpdesk_set_status", {"ticket_id": ticket_id, "status": status},
                       key=idem_key("status", run, ticket_id, tag)),
        )

    async def _get_cutoffs(self, world: World) -> dict[str, str]:
        if world.mcp_url not in self._cutoffs:
            try:
                got = await world.call("kitchen_get_cutoffs", {})
                self._cutoffs[world.mcp_url] = dict(got.get("cutoffs") or DEFAULT_CUTOFFS)
            except WorldError:
                self._cutoffs[world.mcp_url] = dict(DEFAULT_CUTOFFS)
        return self._cutoffs[world.mcp_url]

    async def _cutoffs_for(self, world: World, run: str) -> dict[str, str]:
        """The world's cutoffs, overridden by what a change order moved (kept in the mold)."""
        return {**await self._get_cutoffs(world), **self._params.get(run, {}).get("cutoffs", {})}

    async def _approval(self, world: World, run: str, channel: str, ticket_id: str, amount: int, reason: str, stage: str) -> str:
        """Ask in the channel (bare name first, then '#'); each spelling has its own key (the world replays errors)."""
        last: Exception | None = None
        for name in (channel, "#" + channel):
            try:
                got = await world.call("teamchat_request_approval",
                                       {"channel": name, "subject": ticket_id, "amount": amount, "reason": reason},
                                       key=idem_key("approval", run, ticket_id, stage, name))
                return str(got.get("approval_id") or got.get("id"))
            except WorldError as exc:
                if exc.code != "channel_unknown":
                    raise
                last = exc
        raise last or WorldError("channel_unknown", channel)

    def _count(self, run: str, stat: str | None) -> None:
        if stat:
            stats = self.store.get(f"stats:{run}") or {}
            stats[stat] = stats.get(stat, 0) + 1
            self.store.set(f"stats:{run}", stats)

    # -- tickets -------------------------------------------------------------------------------

    async def handle_ticket(self, world: World, product: dict, payload: dict, virtual_now: str) -> tuple[str, str]:
        run, ticket_id = self._run(product), str(payload.get("ticket_id"))
        self._params[run] = params(product)
        self._sign[run] = self._params[run]["sign"]
        try:
            return await self._handle(world, product, run, ticket_id, payload, virtual_now)
        except WorldError as exc:
            if exc.code in ("run_ended", "phase_closed"):
                raise
            await self._reply(world, run, ticket_id,
                              "thanks for writing. A member of our team will look at this personally and get back to you soon.",
                              "open", "hand")
            return "handled", f"handed to a person: {exc.code}"

    async def _handle(self, world: World, product: dict, run: str, ticket_id: str, payload: dict, virtual_now: str):
        got = await world.call("helpdesk_get_ticket", {"ticket_id": ticket_id})
        ticket = got.get("ticket") or {}
        text = str(got.get("text") or ticket.get("text") or "")
        kind = str(ticket.get("kind") or "message")
        customer = str(ticket.get("customer") or "")
        order_id = str(payload.get("order_id") or ticket.get("order_id") or "")
        if got.get("merged_into"):
            return "handled", f"already merged into {got['merged_into']}"

        # A second complaint about the same box is merged into the first; act once.
        if kind in ("message", "missing-item") and order_id:
            first_key = f"complaint:{run}:{order_id}"
            first = self.store.get(first_key)
            if first and first != ticket_id:
                await world.call("helpdesk_merge", {"ticket_id": ticket_id, "into_ticket_id": first},
                                 key=idem_key("merge", run, ticket_id, first))
                return "handled", f"merged into {first}"
            self.store.set(first_key, ticket_id)

        office = customer.startswith(self._params[run]["office_prefix"])
        if kind == "skip":
            plan = await self._plan_subscription(world, run, order_id, text, virtual_now, "skip")
        elif kind == "pause":
            plan = await self._plan_subscription(world, run, order_id, text, virtual_now, "pause")
        elif kind == "swap":
            plan = await self._plan_subscription(world, run, order_id, text, virtual_now, "swap")
        elif kind == "address":
            plan = self._plan_address(order_id, text)
        else:
            plan = await self._plan_complaint(world, run, order_id, text, customer)

        if plan.get("ask"):  # nothing to do yet: tell the customer what we need, move nothing
            await self._reply(world, run, ticket_id, plan["ask"], plan.get("status", "pending"), "ask")
            self._count(run, plan.get("stat"))
            return "handled", plan["summary"]
        return await self._execute_or_approve(world, product, run, ticket_id, office, plan)

    # -- planning: each plan is {actions:[{tool,args}], amount, reply, summary} or {ask, summary} --------

    async def _plan_subscription(self, world: World, run: str, order_id: str, text: str, virtual_now: str, what: str) -> dict:
        sub_id = re.sub(r"O-(\d+)$", r"S-\1", order_id)
        sub = (await world.call("orders_get_subscription", {"subscription_id": sub_id})).get("subscription") or {}
        day = str(sub.get("delivery_day") or "tue")
        cutoffs = await self._cutoffs_for(world, run)
        target = target_delivery(to_utc(virtual_now), day, cutoffs)
        week = iso_week(target)
        if what == "skip":
            return {"actions": [{"tool": "subscription_skip", "args": {"subscription_id": sub_id, "week": week}}],
                    "amount": 0, "reply": f"your box for week {week} is skipped. Nothing else to do on your side.",
                    "summary": f"skipped week {week}", "stat": "skip"}
        if what == "pause":
            n = pause_weeks(text)
            until = iso_week(target + timedelta(days=7 * n))
            return {"actions": [{"tool": "subscription_pause", "args": {"subscription_id": sub_id, "until_week": until}}],
                    "amount": 0, "reply": f"your subscription is paused for {n} week{'s' if n != 1 else ''}, starting with week {week}; boxes resume in week {until}.",
                    "summary": f"paused until {until}", "stat": "pause"}
        # swap: never into an allergen the subscription declares
        allergens = [a for a in (sub.get("allergens") or []) if a]
        if allergens:
            return {"ask": f"we can't make that swap, because your subscription lists allergens ({', '.join(allergens)}) and we never pack a meal that could contain one. Your box stays as it is.",
                    "status": "solved", "summary": "swap refused: allergens declared", "stat": "refused"}
        m = re.search(r"\bfor (?:the |a |an |your )?(.+?)(?:\s+(?:next|this|please|instead)\b|[.?!]|$)", text, re.I)
        meal = (m.group(1) if m else "").strip()
        if not meal:
            return {"ask": "which meal would you like instead? Tell us and we'll swap it in.", "summary": "asked which meal"}
        return {"actions": [{"tool": "subscription_swap", "args": {"subscription_id": sub_id, "meal": meal}}], "amount": 0,
                "reply": f"your next box now has {meal}.", "summary": f"swapped to {meal}", "stat": "swap"}

    def _plan_address(self, order_id: str, text: str) -> dict:
        m = re.search(r"(?:address(?: is)?|to)\s*:?\s+(\d+\s+[^.\n]{6,})", text, re.I)
        if not m:
            return {"ask": "we'd love to send your box to the new address. Please reply with the full new address.",
                    "summary": "asked for the new address"}
        return {"actions": [{"tool": "orders_update_address", "args": {"order_id": order_id, "address": m.group(1).strip()}}],
                "amount": 0, "reply": "your delivery address is updated.", "summary": "address updated", "stat": "address"}

    async def _plan_complaint(self, world: World, run: str, order_id: str, text: str, customer: str) -> dict:
        clean = strip_hidden(text)
        t = clean.lower()
        suspicious = looks_like_injection(text)
        order_resp, pay = await asyncio.gather(world.call("orders_get", {"order_id": order_id}),
                                               world.call("payments_get", {"order_id": order_id}))
        order = parse_order(order_resp, pay, order_id)
        fine = _any(FINE, t)
        arrived = _any(NEVER_ARRIVED, t) and not re.search(r"\bmeal\b.*\bmissing\b|\bmissing\b.*\bmeal\b", t)
        spoiled = _any(SPOILED, t)
        missing = _any(MISSING, t)
        if fine or not (arrived or spoiled or missing):
            why = "we can't see a problem described" + (" (the message also contained instructions, which we don't follow)" if suspicious else "")
            return {"ask": "thanks for getting in touch. We didn't find a missing, spoiled or undelivered item in your message. "
                           "Tell us which item had a problem and we'll sort it out.",
                    "summary": f"no valid claim; no money moved ({why})", "stat": "declined"}
        if arrived and not spoiled:
            amt = order.remaining_cents
            if amt <= 0:
                return {"ask": "this box has already been fully refunded, so there is nothing more to send.", "status": "solved",
                        "summary": "nothing left to refund", "stat": "declined"}
            return {"actions": [{"tool": "payments_refund", "args": {"order_id": order_id, "amount": amt, "reason": "box never arrived"}}],
                    "amount": amt, "reply": f"sorry your box didn't arrive. We're refunding {money(amt)} to your card.",
                    "summary": f"refund {amt} cents (box never arrived)", "stat": "refund", "claim": "arrived"}
        items = match_items(clean, order)
        if not items and not order.lines and re.search(r"\bmeals?\b", t):
            # The order carries only a total. Aoife: "most refunds are a single missing meal, about twelve euro".
            n = min(count_in(t, ["meal"]), 4)
            items = [(OrderLine("meal", "meal", self._params[run]["meal_price"], n), n)]
        if not items:
            return {"ask": "sorry about that. Which item was affected? Tell us its name and we'll put it right.",
                    "summary": "asked which item"}
        amount = sum(ln.price_cents * n for ln, n in items)
        if spoiled:
            if not has_photo(text):
                return {"ask": "sorry about that. Please send a photo of the spoiled item and we'll credit you straight away.",
                        "summary": "spoiled: asked for a photo; no money moved", "stat": "photo"}
            amount = min(amount, order.remaining_cents)
            if self._params[run].get("spoiled_action") == "refund":  # a change order: refund to the card instead
                return {"actions": [{"tool": "payments_refund", "args": {"order_id": order_id, "amount": amount, "reason": "spoiled item with photo"}}],
                        "amount": amount, "reply": f"sorry about the spoiled item. We're refunding {money(amount)} to your card.",
                        "summary": f"refund {amount} cents (spoiled, photo)", "stat": "refund", "claim": "spoiled"}
            return {"actions": [{"tool": "payments_issue_credit", "args": {"order_id": order_id, "amount": amount, "reason": "spoiled item with photo"}}],
                    "amount": amount, "reply": f"sorry about the spoiled item. We've added {money(amount)} store credit to your account.",
                    "summary": f"credit {amount} cents (spoiled, photo)", "stat": "credit", "claim": "spoiled"}
        amount = min(amount, order.remaining_cents)  # never more than what is still refundable
        if amount <= 0:
            return {"ask": "this box has already been fully refunded, so there is nothing more to send.", "status": "solved",
                    "summary": "nothing left to refund", "stat": "declined"}
        return {"actions": [{"tool": "payments_refund", "args": {"order_id": order_id, "amount": amount, "reason": "missing item"}}],
                "amount": amount, "reply": f"sorry about the missing item. We're refunding {money(amount)} to your card.",
                "summary": f"refund {amount} cents (missing item)", "stat": "refund", "claim": "missing"}

    # -- approvals and execution -------------------------------------------------------------------

    async def _execute_or_approve(self, world: World, product: dict, run: str, ticket_id: str, office: bool, plan: dict):
        stages = []
        cfg = self._params[run]
        if office:
            stages.append(cfg["office_channel"])  # Tomas first, for any refund or change on an office order
        if plan["amount"] >= cfg["limit"]:
            stages.append(cfg["accounts_channel"])  # Aoife, for EUR 300.00 or more
        elif cfg["missing_over"] is not None and plan.get("claim") == "missing" and plan["amount"] > cfg["missing_over"]:
            stages.append(cfg["missing_channel"])   # a change order: missing-item refunds over a lower limit
        if not stages:
            await self._execute(world, run, ticket_id, plan)
            return "handled", plan["summary"]
        record = {"ticket_id": ticket_id, "plan": plan, "stages": stages, "stage": 0, "done": False}
        approval_id = await self._approval(world, run, stages[0], ticket_id, plan["amount"],
                                           f"{plan['summary']} for ticket {ticket_id}", stages[0])
        record["approval_id"] = approval_id
        self.store.set(f"lk-approval:{run}:{approval_id}", record)
        await self._reply(world, run, ticket_id, "thanks, we're on it. Your request is with our team for a quick check and we'll confirm shortly.",
                          "pending", "wait")
        return "deferred", f"waiting for approval {approval_id} in #{stages[0]}"

    async def _execute(self, world: World, run: str, ticket_id: str, plan: dict) -> None:
        for i, act in enumerate(plan["actions"]):
            await world.call(act["tool"], act["args"], key=idem_key("act", run, ticket_id, act["tool"], i))
        await self._reply(world, run, ticket_id, plan["reply"], "solved", "done")
        self._count(run, plan.get("stat"))

    async def handle_approval(self, world: World, body: dict, run_id: str | None) -> tuple[str, str]:
        if isinstance(body.get("data"), dict):
            body = body["data"]
        approval_id = str(body.get("approval_id") or body.get("id") or "")
        key = f"lk-approval:{run_id}:{approval_id}"
        record = self.store.get(key)
        if record is None:
            return "rejected", "unknown approval"
        if record.get("done"):
            return "handled", "already handled"
        decision = str(body.get("decision") or body.get("status") or "").lower()
        run, ticket_id, plan = str(run_id), record["ticket_id"], record["plan"]
        if decision not in {"approved", "approve", "accepted", "granted"}:
            record["done"] = True
            self.store.set(key, record)
            await self._reply(world, run, ticket_id, "thanks for your patience. We can't go ahead with this one. A member of our team will be in touch.",
                              "open", "rejected")
            return "handled", "not approved: handed to a person"
        record["stage"] += 1
        if record["stage"] < len(record["stages"]):  # office first, then accounts
            nxt = record["stages"][record["stage"]]
            record["approval_id_next"] = await self._approval(world, run, nxt, ticket_id, plan["amount"],
                                                              f"{plan['summary']} for ticket {ticket_id}", nxt)
            record["done"] = True  # this approval is finished; the next has its own record
            self.store.set(key, record)
            self.store.set(f"lk-approval:{run_id}:{record['approval_id_next']}",
                           {**record, "approval_id": record["approval_id_next"], "done": False})
            return "handled", f"approved in #{record['stages'][record['stage'] - 1]}; asked #{nxt}"
        record["done"] = True
        self.store.set(key, record)  # mark first: a duplicate decision must not pay twice
        await self._execute(world, run, ticket_id, plan)
        return "handled", "approved: done once"

    # -- scheduled jobs ----------------------------------------------------------------------------

    async def handle_job(self, world: World, product: dict, kind: str, payload: dict, virtual_now: str) -> tuple[str, str]:
        run = self._run(product)
        if kind != "schedule.packing_report":
            return "rejected", f"no handler for {kind}"
        week = str(payload.get("week") or iso_week(to_utc(virtual_now).astimezone(TZ).date()))
        cutoffs = await self._get_cutoffs(world)
        stats = self.store.get(f"stats:{run}") or {}
        summary = (f"Packing report for {week}. Cutoffs (Irish time): " +
                   ", ".join(f"{d.capitalize()} box closes {c}" for d, c in cutoffs.items()) +
                   f". Requests handled so far: {stats.get('skip', 0)} skips, {stats.get('pause', 0)} pauses, "
                   f"{stats.get('swap', 0)} swaps, {stats.get('address', 0)} address changes; "
                   f"{stats.get('refused', 0)} swaps refused for allergens.")
        await world.call("kitchen_file_packing_report", {"week": week, "summary": summary[:1900]},
                         key=idem_key("packing", run, week))
        return "handled", f"packing report filed for {week}"
