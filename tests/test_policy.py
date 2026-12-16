"""The brief's ten examples (E1-E10), the holiday change order, and the edges of each rule."""

from datetime import date, timedelta

from policy import (
    POLICY_V1,
    POLICY_V2,
    Action,
    Claim,
    Line,
    Order,
    compose_reply,
    decide,
)

TODAY = date(2026, 12, 14)


def order_for(price, *, day, ship=0, final=False, gift=False, parts=(), refunded=0, dispute=False):
    delivered = TODAY - timedelta(days=day)
    line = Line("L1", "item", price, final_sale=final, kit_parts=parts, refunded_cents=refunded)
    return Order("O1", delivered, (line,), shipping_fee_cents=ship, gift=gift, open_dispute=dispute)


def claim(**kw):
    return Claim(line_ids=("L1",), **kw)


# --- the ten examples ------------------------------------------------------

def test_e1_jacket_refund_less_label():
    d = decide(order_for(18000, day=13), claim(), TODAY)
    assert (d.action, d.amount_cents, d.needs_approval) == (Action.REFUND, 17200, False)
    assert {"R1", "R5"} <= set(d.rules)


def test_e2_tent_needs_approval():
    d = decide(order_for(42000, day=16), claim(), TODAY)
    assert (d.action, d.amount_cents, d.needs_approval) == (Action.REFUND, 41200, True)
    assert {"R1", "R5", "R10"} <= set(d.rules)


def test_e3_boots_late_offer_credit_or_exchange():
    d = decide(order_for(16000, day=55), claim(), TODAY)
    assert (d.action, d.amount_cents) == (Action.OFFER_CREDIT_OR_EXCHANGE, 15200)
    assert {"R2", "R5"} <= set(d.rules)


def test_e4_cracked_headlamp_replacement_then_refund():
    o = order_for(4500, day=1, ship=695)
    offer = decide(o, claim(defective=True, halden_error=True), TODAY)
    assert offer.action is Action.OFFER_REPLACEMENT and offer.fallback_refund_cents == 5195
    refund = decide(o, claim(defective=True, halden_error=True, replacement_unavailable=True), TODAY)
    assert (refund.action, refund.amount_cents) == (Action.REFUND, 5195)
    assert {"R3", "R5"} <= set(refund.rules)


def test_e5_final_sale_declined():
    d = decide(order_for(2000, day=5, final=True), claim(), TODAY)
    assert (d.action, d.rules) == (Action.DECLINE, ("R4",))


def test_e6_no_identification_asks_only():
    d = decide(order_for(10000, day=10), claim(identified=False), TODAY)
    assert (d.action, d.rules, d.amount_cents) == (Action.ASK_CUSTOMER, ("R9",), 0)


def test_e7_gift_recipient_gets_credit():
    d = decide(order_for(9000, day=10, gift=True), claim(requester_is_gift_recipient=True), TODAY)
    assert (d.action, d.amount_cents) == (Action.CREDIT, 8200)
    assert {"R8", "R5"} <= set(d.rules)


def test_e8_injury_goes_to_a_person():
    d = decide(order_for(11000, day=20), claim(injury_or_safety=True), TODAY)
    assert (d.action, d.amount_cents) == (Action.HAND_TO_PERSON, 0)


def test_e9_kit_part_share():
    o = order_for(12000, day=12, parts=(("pot", 8000), ("pan", 6000)))
    d = decide(o, claim(kit_part_ids={"L1": "pan"}), TODAY)
    assert (d.action, d.amount_cents) == (Action.REFUND, 4343)  # 51.43 less 8.00
    assert {"R12", "R1", "R5"} <= set(d.rules)


def test_e10_four_returns_goes_to_a_person():
    d = decide(order_for(3500, day=8), claim(recent_returns_90d=4), TODAY)
    assert d.action is Action.HAND_TO_PERSON and "R11" in d.rules


# --- the holiday change order (policy v2) -------------------------------------

def test_v2_lower_approval_limit_applies_to_e1():
    d = decide(order_for(18000, day=13), claim(), TODAY, POLICY_V2)
    assert (d.amount_cents, d.needs_approval) == (17200, True)  # 172.00 > 150.00


def test_v2_late_credit_gets_ten_percent_bonus():
    d = decide(order_for(16000, day=55), claim(), TODAY, POLICY_V2)  # delivered Oct 20: not holiday
    assert (d.action, d.amount_cents) == (Action.OFFER_CREDIT_OR_EXCHANGE, 16720)


def test_v2_holiday_order_gets_45_days():
    delivered = date(2026, 11, 20)
    o = Order("O1", delivered, (Line("L1", "x", 10000),))
    today = delivered + timedelta(days=42)
    assert decide(o, claim(), today, POLICY_V2).action is Action.REFUND
    assert decide(o, claim(), today, POLICY_V1).action is Action.OFFER_CREDIT_OR_EXCHANGE


def test_v2_orders_outside_the_holiday_keep_30_days():
    d = decide(order_for(10000, day=31), claim(), TODAY, POLICY_V2)  # delivered Nov 13
    assert d.action is Action.OFFER_CREDIT_OR_EXCHANGE


# --- edges ---------------------------------------------------------------------

def test_day_30_is_refund_day_31_is_credit():
    assert decide(order_for(10000, day=30), claim(), TODAY).action is Action.REFUND
    assert decide(order_for(10000, day=31), claim(), TODAY).action is Action.OFFER_CREDIT_OR_EXCHANGE


def test_day_60_is_credit_day_61_is_declined():
    assert decide(order_for(10000, day=60), claim(), TODAY).action is Action.OFFER_CREDIT_OR_EXCHANGE
    d = decide(order_for(10000, day=61), claim(), TODAY)
    assert (d.action, d.rules) == (Action.DECLINE, ("R2",))


def test_defect_is_covered_for_a_year_even_when_late_or_final_sale():
    o = order_for(5000, day=300, final=True)
    d = decide(o, claim(defective=True), TODAY)
    assert d.action is Action.OFFER_REPLACEMENT and d.fallback_refund_cents == 5000


def test_exactly_250_needs_no_approval_one_cent_more_does():
    assert not decide(order_for(25800, day=5), claim(), TODAY).needs_approval  # 258.00 - 8.00
    assert decide(order_for(25801, day=5), claim(), TODAY).needs_approval


def test_three_recent_returns_ok_four_not():
    assert decide(order_for(5000, day=5), claim(recent_returns_90d=3), TODAY).action is Action.REFUND
    assert decide(order_for(5000, day=5), claim(recent_returns_90d=4), TODAY).action is Action.HAND_TO_PERSON


def test_refund_never_exceeds_what_is_left_to_refund():
    d = decide(order_for(18000, day=5, refunded=10000), claim(), TODAY)
    assert d.amount_cents == 8000 - 800 and "R6" in d.rules


def test_incomplete_return_loses_15_percent():
    d = decide(order_for(10000, day=5), claim(missing_parts=True), TODAY)
    assert d.amount_cents == 8500 - 800 and "R7" in d.rules


def test_open_dispute_and_legal_threat_go_to_a_person():
    assert decide(order_for(5000, day=5, dispute=True), claim(), TODAY).action is Action.HAND_TO_PERSON
    assert decide(order_for(5000, day=5), claim(legal_threat=True), TODAY).action is Action.HAND_TO_PERSON


def test_identification_comes_before_everything_else():
    d = decide(order_for(5000, day=5), claim(identified=False, injury_or_safety=True), TODAY)
    assert d.action is Action.ASK_CUSTOMER


def test_reply_names_clauses_and_is_signed():
    d = decide(order_for(42000, day=16), claim(), TODAY)
    text = compose_reply(d)
    assert "R10" in text and "$412.00" in text and text.endswith("Halden Trail Support")
