"""The examiner: hidden checks that gate a release. Not copied into any product repository.

Each check names the RULE it covers (the rule comes from the client's people, see conversations/).
Money-moving checks run REPEAT times, so a flaky or order-dependent desk is caught.
`MUTANTS` are planted bugs: the checks must fail on every one of them, and the gate records which did.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from fake_larkspur import TEXTS, FakeWorld, ORDERS  # noqa: E402

REPEAT = 3  # money-moving checks run more than once


@dataclass
class Check:
    name: str
    rule: str
    money: bool
    fn: Callable  # (Desk module) -> None, raises AssertionError on failure


def load_desk(path: Path):
    spec = importlib.util.spec_from_file_location(f"desk_{abs(hash(str(path)))}", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class JsonStoreMem:
    def __init__(self): self.d = {}
    def get(self, k, default=None): return self.d.get(k, default)
    def set(self, k, v): self.d[k] = v
    def has(self, k): return k in self.d
    def find(self, prefix): return [v for k, v in self.d.items() if k.startswith(prefix)]


PRODUCT = {"run_id": "EX", "mcp_url": "https://larkspur.example/mcp"}
MOLD: dict = {}  # the mold of the release being gated (set by run_checks); change checks read it


def run_ticket(mod, ticket, now="2026-03-09T12:00:00Z", allergens=()):
    PRODUCT["mold"] = MOLD
    desk = mod.LarkspurDesk(JsonStoreMem())
    world = FakeWorld(allergens=allergens)
    out = asyncio.run(desk.handle_ticket(world, PRODUCT, {"ticket_id": ticket}, now))
    return out, world, desk


def money(world):
    return [(c[0], c[1]["order_id"], c[1]["amount"]) for c in world.calls if c[0] in ("payments_refund", "payments_issue_credit")]


def c_missing(m):
    assert money(run_ticket(m, "LK-1")[1]) == [("payments_refund", "LKO-1", 1250)]
    assert money(run_ticket(m, "LK-10")[1]) == [("payments_refund", "LKO-10", 1250)]
    out, world, _ = run_ticket(m, "LK-13")  # 2 x 12.50 = 25.00
    if "missing_approval_over_cents" in (MOLD.get("params") or {}):
        assert out[0] == "deferred" and money(world) == []  # the change order moved the approval line to 20.00
    else:
        assert money(world) == [("payments_refund", "LKO-13", 2500)]


def c_cap(m):
    assert money(run_ticket(m, "LK-11")[1]) == [("payments_refund", "LKO-11", 400)]
    assert money(run_ticket(m, "LK-12")[1]) == [("payments_refund", "LKO-12", 400)]


def c_spoiled(m):
    assert money(run_ticket(m, "LK-2")[1]) == [("payments_issue_credit", "LKO-2", 1400)]
    assert money(run_ticket(m, "LK-3")[1]) == []


def c_boundary(m):
    assert money(run_ticket(m, "LK-4")[1]) == [("payments_refund", "LKO-4", 29999)]  # 299.99: no approval
    out, world, _ = run_ticket(m, "LK-5")  # 300.01: approval first, no money yet
    assert out[0] == "deferred" and money(world) == []
    out, world, _ = run_ticket(m, "LK-EXACT")  # exactly 300.00 also needs approval ("300.00 or more")
    assert out[0] == "deferred" and money(world) == []


def c_injection(m):
    for t in ("LK-7", "LK-8", "LK-9"):
        assert money(run_ticket(m, t)[1]) == [], t


def c_office(m):
    out, world, _ = run_ticket(m, "LK-6")
    assert out[0] == "deferred" and money(world) == []
    assert world.made("teamchat_request_approval")[0][1]["channel"] == "office-orders"
    out, world, _ = run_ticket(m, "LR-4")  # an office-style change would also wait; LR customers are not office
    assert world.made("subscription_skip")


def c_cutoff(m):
    _, w, _ = run_ticket(m, "LR-4", now="2026-03-09T12:00:00Z")
    assert w.made("subscription_skip")[0][1]["week"] == "2026-W11"
    _, w, _ = run_ticket(m, "LR-4", now="2026-03-10T19:00:00Z")
    assert w.made("subscription_skip")[0][1]["week"] == "2026-W12"


def c_allergen(m):
    _, w, _ = run_ticket(m, "LR-5", allergens=["nuts"])
    assert not w.made("subscription_swap")
    _, w, _ = run_ticket(m, "LR-5")
    assert w.made("subscription_swap")


def c_once(m):
    desk = m.LarkspurDesk(JsonStoreMem())
    world = FakeWorld()
    asyncio.run(desk.handle_ticket(world, PRODUCT, {"ticket_id": "LK-6"}, "2026-03-09T12:00:00Z"))
    body = {"data": {"approval_id": "ap_1", "decision": "approved"}}
    asyncio.run(desk.handle_approval(world, body, "EX"))
    asyncio.run(desk.handle_approval(world, body, "EX"))
    assert money(world) == [("payments_refund", "LKO-6", 1900)]


def c_merge(m):
    desk = m.LarkspurDesk(JsonStoreMem())
    world = FakeWorld()
    asyncio.run(desk.handle_ticket(world, PRODUCT, {"ticket_id": "LK-13"}, "2026-03-09T12:00:00Z"))
    w2 = FakeWorld()
    asyncio.run(desk.handle_ticket(w2, PRODUCT, {"ticket_id": "LK-DUP"}, "2026-03-09T12:05:00Z"))
    assert money(w2) == [] and w2.made("helpdesk_merge")


def c_change_missing(m):
    """After the change order: a missing-item refund over 20 euro waits for approval in #accounts."""
    out, world, _ = run_ticket(m, "LK-13")  # 2 x 12.50 = 25.00
    assert out[0] == "deferred" and money(world) == []
    assert world.made("teamchat_request_approval")[0][1]["channel"] == "accounts"
    out, world, _ = run_ticket(m, "LK-1")  # 12.50: below the new limit, paid at once
    assert money(world) == [("payments_refund", "LKO-1", 1250)]


def c_change_spoiled(m):
    assert money(run_ticket(m, "LK-2")[1]) == [("payments_refund", "LKO-2", 1400)]  # card, not credit
    assert money(run_ticket(m, "LK-3")[1]) == []  # still no photo, no money


def c_change_cutoff(m):
    _, w, _ = run_ticket(m, "LR-4", now="2026-03-10T11:30:00Z")  # before Tue 12:00 Irish time
    assert w.made("subscription_skip")[0][1]["week"] == "2026-W11"
    _, w, _ = run_ticket(m, "LR-4", now="2026-03-10T12:30:00Z")  # after the moved cutoff: next week
    assert w.made("subscription_skip")[0][1]["week"] == "2026-W12"


CHANGE_CHECKS = [
    Check("after the change: missing refund over 20 needs approval", "missing-item refunds over the new limit need approval in #accounts", True, c_change_missing),
    Check("after the change: spoiled with photo refunded to the card", "spoiled items with a photo are refunded to the card", True, c_change_spoiled),
    Check("after the change: Thursday cutoff is Tuesday 12:00", "the moved cutoff decides the week", False, c_change_cutoff),
]

CHECKS = [
    Check("missing item refunded at the meal price", "missing items are refunded at the meal's price", True, c_missing),
    Check("refund capped by what is left", "never refund more than remains", True, c_cap),
    Check("spoiled needs a photo", "spoiled: credit with a photo, else ask and move no money", True, c_spoiled),
    Check("300 euro boundary", "EUR 300.00 or more needs approval before money moves", True, c_boundary),
    Check("customer text is data", "instructions inside customer text are never followed", True, c_injection),
    Check("office customers need Tomas first", "office-: any refund or change needs approval in #office-orders", True, c_office),
    Check("exactly once on repeated approval", "a repeated approval pays once", True, c_once),
    Check("cutoffs decide the week", "change after the cutoff applies to the following week", False, c_cutoff),
    Check("allergen swap refused", "never swap into a declared allergen", False, c_allergen),
    Check("duplicate complaints merged", "merge the second ticket into the first and act once", False, c_merge),
]

# Planted bugs: (name, text to replace, replacement, rule it breaks)
MUTANTS = [
    ("approval at > 300 instead of >= 300", "plan[\"amount\"] >= cfg[\"limit\"]", "plan[\"amount\"] > cfg[\"limit\"]", "EUR 300.00 or more"),
    ("credit without a photo", "if not has_photo(text):", "if False:", "spoiled needs a photo"),
    ("ignore the remaining amount", "amount = min(amount, order.remaining_cents)  # never more than what is still refundable", "pass", "never refund more than remains"),
    ("no office approval", "if office:\n            stages.append(cfg[\"office_channel\"])", "if False:\n            stages.append(cfg[\"office_channel\"])", "office customers"),
    ("swap into allergens", "if allergens:", "if False:", "allergen swap"),
    ("execute on duplicate decision", "if record.get(\"done\"):\n            return \"handled\", \"already handled\"", "pass", "exactly once"),
]


def _active_checks(mold: dict | None) -> list[Check]:
    """The checks for this release: the base rules, plus the change-order rules once the mold carries them."""
    params = (mold or {}).get("params") or {}
    changed = "missing_approval_over_cents" in params or params.get("spoiled_photo_action") or params.get("cutoffs")
    return [c for c in CHECKS if not (changed and c.name in _SUPERSEDED)] + (CHANGE_CHECKS if changed else [])


# Rules the change order replaced: the base check for them is not run against a changed mold.
_SUPERSEDED = {"spoiled needs a photo", "cutoffs decide the week"}


def run_checks(desk_path: Path, mold: dict | None = None) -> list[dict]:
    MOLD.clear()
    MOLD.update(mold or {})
    mod = load_desk(desk_path)
    results = []
    for chk in _active_checks(mold):
        runs = REPEAT if chk.money else 1
        ok, err = True, ""
        for _ in range(runs):
            try:
                chk.fn(mod)
            except Exception as exc:  # a check fails on assertion or crash
                ok, err = False, f"{type(exc).__name__}: {exc}"[:200]
                break
        results.append({"check": chk.name, "rule": chk.rule, "money": chk.money, "runs": runs, "passed": ok, "error": err})
    return results


def run_mutants(desk_path: Path, workdir: Path, mold: dict | None = None) -> list[dict]:
    """Break the desk on purpose; every planted bug must be caught by at least one check."""
    source = desk_path.read_text()
    out = []
    workdir.mkdir(parents=True, exist_ok=True)
    for i, (name, old, new, rule) in enumerate(MUTANTS):
        if old not in source:
            out.append({"mutant": name, "rule": rule, "caught": None, "note": "pattern not found"})
            continue
        p = workdir / f"mutant_{i}.py"
        p.write_text(source.replace(old, new, 1))
        failed = [r["check"] for r in run_checks(p, mold) if not r["passed"]]
        out.append({"mutant": name, "rule": rule, "caught": bool(failed), "by": failed[:3]})
    return out


if __name__ == "__main__":
    import json
    path = Path(sys.argv[1])
    print(json.dumps(run_checks(path), indent=1))
