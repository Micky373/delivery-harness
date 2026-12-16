"""Halden Trail returns policy (R1-R12) as plain code. No I/O, no model, no clock.

``decide(order, claim, today, config)`` returns a Decision. ``today`` is the scenario's
virtual date (``virtual_now``), never the machine's clock. Money is whole cents.

A model's only job is to turn the customer's words into a ``Claim`` (was it defective, was it
used, is there an injury ...). Everything after that is arithmetic and rules, checked by tests.

Choices the policy text does not settle are marked ASSUMPTION; confirm them with the client.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum


class Action(str, Enum):
    ASK_CUSTOMER = "ask_customer"
    DECLINE = "decline"
    HAND_TO_PERSON = "hand_to_person"
    REFUND = "refund"
    CREDIT = "credit"  # store credit given now (gift recipients, accepted late returns)
    OFFER_CREDIT_OR_EXCHANGE = "offer_credit_or_exchange"  # late return: customer chooses
    OFFER_REPLACEMENT = "offer_replacement"  # defect: replacement first, refund as fallback


@dataclass(frozen=True)
class PolicyConfig:
    version: int = 1
    approval_limit_cents: int = 25_000  # R10: above this waits for approval; equal does not
    label_fee_cents: int = 800  # R5
    window_days: int = 30  # R1
    holiday_window_days: int | None = None
    holiday_start: date | None = None  # delivered on or after
    holiday_end: date | None = None  # delivered on or before
    late_bonus_pct: int = 0  # extra store credit on late returns, after the label fee
    late_limit_days: int = 60  # R2: credit/exchange up to here; ASSUMPTION: unchanged by holiday
    defect_days: int = 365  # R3
    max_recent_returns: int = 3  # R11: more than this in the last 90 days


POLICY_V1 = PolicyConfig()
POLICY_V2 = PolicyConfig(
    version=2,
    approval_limit_cents=15_000,
    holiday_window_days=45,
    holiday_start=date(2026, 11, 15),
    holiday_end=date(2026, 12, 31),
    late_bonus_pct=10,
)


@dataclass(frozen=True)
class Line:
    line_id: str
    name: str
    paid_cents: int
    final_sale: bool = False
    kit_parts: tuple[tuple[str, int], ...] = ()  # (part_id, list price in cents)
    refunded_cents: int = 0  # already refunded or credited on this line (paid - remaining)
    kit_names: tuple[tuple[str, str], ...] = ()  # (part_id, readable name), to match the customer's words


@dataclass(frozen=True)
class Order:
    order_id: str
    delivered: date
    lines: tuple[Line, ...]
    shipping_fee_cents: int = 0
    gift: bool = False
    open_dispute: bool = False
    email: str = ""


@dataclass(frozen=True)
class Claim:
    """What the customer's message means, in structured form."""

    line_ids: tuple[str, ...]
    identified: bool = True  # R9: an order number, or an email that matches the order
    recent_returns_90d: int = 0
    defective: bool = False  # not working in normal use
    halden_error: bool = False  # wrong item or damaged on arrival (defective also counts)
    used: bool = False  # worn or used (not original condition)
    missing_parts: bool = False  # R7
    injury_or_safety: bool = False  # R11
    legal_threat: bool = False  # R11
    kit_part_ids: dict[str, str] = field(default_factory=dict)  # line_id -> part returned
    requester_is_gift_recipient: bool = False  # R8
    replacement_unavailable: bool = False  # defect: out of stock or the customer declined


@dataclass(frozen=True)
class Decision:
    action: Action
    rules: tuple[str, ...]
    reason: str
    amount_cents: int = 0
    needs_approval: bool = False  # R10 (for an offer: when the customer accepts)
    fallback_refund_cents: int = 0  # OFFER_REPLACEMENT: refund if no replacement
    line_amounts: dict[str, int] = field(default_factory=dict)  # item money per line, in cents


def cents(value: Decimal | int) -> int:
    return int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def money(amount_cents: int) -> str:
    return f"${amount_cents / 100:,.2f}"


def window_for(order: Order, cfg: PolicyConfig) -> int:
    """R1 window in days for this order (the holiday window applies by delivery date)."""
    if (
        cfg.holiday_window_days is not None
        and cfg.holiday_start is not None
        and cfg.holiday_end is not None
        and cfg.holiday_start <= order.delivered <= cfg.holiday_end
    ):
        return cfg.holiday_window_days
    return cfg.window_days


def _item_cents(line: Line, claim: Claim, *, defect: bool) -> int:
    """Money for one returned line: R12 kit share, R7 deduction, R6 cap."""
    base = line.paid_cents
    part_id = claim.kit_part_ids.get(line.line_id)
    if line.kit_parts and part_id is not None:  # R12
        prices = dict(line.kit_parts)
        base = cents(Decimal(line.paid_cents) * prices[part_id] / sum(prices.values()))
    if claim.missing_parts and not defect:  # R7: 15% off the item
        base = cents(Decimal(base) * Decimal("0.85"))
    return min(base, max(line.paid_cents - line.refunded_cents, 0))  # R6


def _hand(rules: tuple[str, ...], reason: str) -> Decision:
    return Decision(Action.HAND_TO_PERSON, rules, reason)


def decide(order: Order, claim: Claim, today: date, cfg: PolicyConfig = POLICY_V1) -> Decision:
    # R9: no identification -> ask, and take no other action.
    if not claim.identified:
        return Decision(Action.ASK_CUSTOMER, ("R9",), "Needs an order number or the email on the order.")

    # R11: some cases always go to a person.
    if claim.injury_or_safety:
        return _hand(("R11",), "Injury or safety incident.")
    if claim.legal_threat:
        return _hand(("R11",), "Legal threat.")
    if order.open_dispute:
        return _hand(("R11",), "Open payment dispute on the order.")
    if claim.recent_returns_90d > cfg.max_recent_returns:
        return _hand(("R11",), f"More than {cfg.max_recent_returns} returns in the last 90 days.")

    lines = [ln for ln in order.lines if ln.line_id in claim.line_ids]
    if not lines:
        return Decision(Action.ASK_CUSTOMER, (), "Could not tell which item is being returned.")
    days = (today - order.delivered).days  # delivery day is day 0
    if days < 0:
        return _hand((), "Delivery date is after today.")

    defect = claim.defective and days <= cfg.defect_days
    halden_error = defect or claim.halden_error

    # Per-line outcome, so a mixed ticket can be spotted.
    window = window_for(order, cfg)
    outcomes: set[str] = set()
    for ln in lines:
        if defect:
            outcomes.add("defect")  # R3 beats R4 final sale and R2 lateness
        elif ln.final_sale:
            outcomes.add("final_sale")  # R4
        elif claim.used:
            outcomes.add("used")
        elif days <= window:
            outcomes.add("window")  # R1
        elif days <= cfg.late_limit_days:
            outcomes.add("late")  # R2
        else:
            outcomes.add("too_late")  # R2 after day 60
    if len(outcomes) > 1:  # ASSUMPTION: a ticket mixing outcomes goes to a person
        return _hand((), "Items on this ticket need different outcomes.")
    outcome = outcomes.pop()

    if outcome == "final_sale":
        return Decision(Action.DECLINE, ("R4",), "Final-sale items cannot be returned unless defective.")
    if outcome == "too_late":
        return Decision(Action.DECLINE, ("R2",), f"Past day {cfg.late_limit_days}; no return unless defective.")
    if outcome == "used":  # ASSUMPTION: R1/R2 cover unused items only; used and not defective -> a person
        return _hand(("R1",), "Item is used and not defective; the policy covers unused items.")

    line_amounts = {ln.line_id: _item_cents(ln, claim, defect=defect) for ln in lines}
    gross = sum(line_amounts.values())

    # R5: Halden Trail's error -> free label and the shipping fee back; otherwise one $8 label fee.
    if halden_error:
        total = gross + order.shipping_fee_cents  # ASSUMPTION: whole shipping fee, once per order
        rules = ["R3" if defect else "R1", "R5"]
    else:
        total = max(gross - cfg.label_fee_cents, 0)
        rules = ["R1" if outcome == "window" else "R2", "R5"]
    if claim.missing_parts and not defect:
        rules.append("R7")
    if any(ln.kit_parts and ln.line_id in claim.kit_part_ids for ln in lines):
        rules.append("R12")
    if any(ln.paid_cents - ln.refunded_cents < ln.paid_cents for ln in lines):
        rules.append("R6")

    gift = order.gift and claim.requester_is_gift_recipient
    if gift:
        rules.append("R8")

    if outcome == "defect" and not claim.replacement_unavailable:
        return Decision(
            Action.OFFER_REPLACEMENT,
            tuple(rules),
            "Offer a replacement first; refund in full if unavailable or declined.",
            fallback_refund_cents=total,
            needs_approval=total > cfg.approval_limit_cents,
            line_amounts=line_amounts,
        )

    if outcome == "late" and not gift:
        total += cents(Decimal(total) * cfg.late_bonus_pct / 100)  # bonus after the label fee
    action = Action.CREDIT if gift else Action.REFUND
    if outcome == "late" and not gift:
        action = Action.OFFER_CREDIT_OR_EXCHANGE
    needs_approval = total > cfg.approval_limit_cents  # R10: strictly above
    if needs_approval:
        rules.append("R10")
    return Decision(
        action,
        tuple(dict.fromkeys(rules)),
        "Decision follows the cited rules.",
        amount_cents=total,
        needs_approval=needs_approval,
        line_amounts=line_amounts,
    )


def compose_reply(decision: Decision) -> str:
    """Plain, short reply that names the clauses and signs the support team."""
    clauses = ", ".join(decision.rules)
    amount = money(decision.amount_cents)
    a = decision.action
    if a is Action.ASK_CUSTOMER:
        body = "Please send your order number, or the email address on the order, so we can help (R9)."
    elif a is Action.DECLINE:
        body = f"We cannot accept this return ({clauses}). {decision.reason}"
    elif a is Action.HAND_TO_PERSON:
        body = "A member of our team will review your request personally and reply soon."
    elif a is Action.REFUND:
        body = f"We are refunding {amount} to your original payment method ({clauses})."
        if decision.needs_approval:
            body = f"Your refund of {amount} is waiting for approval ({clauses}). We will update you."
    elif a is Action.CREDIT:
        body = f"We are issuing {amount} in store credit ({clauses})."
        if decision.needs_approval:
            body = f"Your store credit of {amount} is waiting for approval ({clauses}). We will update you."
    elif a is Action.OFFER_CREDIT_OR_EXCHANGE:
        body = f"This return is past the refund window. We can offer {amount} in store credit or an exchange ({clauses}). Which would you like?"
    else:  # OFFER_REPLACEMENT
        body = f"We are sorry about the fault. We can send a replacement with a free return label ({clauses}). Would you like that?"
    return f"{body}\n\nHalden Trail Support"
