"""Front door: repeats change nothing; unknown tools are refused."""

import asyncio

import pytest

from frontdoor import FrontDoor, UnknownTool
from relay import redact
from state import JsonStore


def run(coro):
    return asyncio.run(coro)


def door() -> FrontDoor:
    return FrontDoor(JsonStore(None), logs_dir=None)


def test_describe_matches_the_contract_shape():
    out = run(door().call("describe", {}))
    assert out["contract_version"] == "1"
    assert {"name", "version", "repo_url", "harnesses", "models"} <= out.keys()


def test_same_order_id_is_one_order():
    d = door()
    first = run(d.call("submit_order", {"order_id": "o1", "run_id": "r1"}))
    second = run(d.call("submit_order", {"order_id": "o1", "run_id": "r1", "kind": "change"}))
    assert first == second
    assert first["accepted"] is True


def test_same_request_id_returns_first_result():
    d = door()
    first = run(d.call("deliver", {"request_id": "q1"}))
    second = run(d.call("deliver", {"request_id": "q1", "payload": {"x": 1}}))
    assert first == second


def test_order_status_has_no_nulls_and_no_release_yet():
    d = door()
    run(d.call("submit_order", {"order_id": "o9"}))
    for order_id in ("o9", "never-seen"):
        out = run(d.call("order_status", {"order_id": order_id}))
        assert None not in out.values()
        assert "release" not in out
        assert isinstance(out["stage"], str) and isinstance(out["note"], str)


def test_unknown_tool_is_refused():
    with pytest.raises(UnknownTool):
        run(door().call("nope", {}))


def test_duplicate_webhook_is_recorded_once():
    d = door()
    item = {"run_id": "r1", "webhook_id": "w1", "type": "approval.decided"}
    run(d.webhook(item))
    first = d.store.get("webhook:r1:w1")
    run(d.webhook(item))
    assert first is not None and d.store.get("webhook:r1:w1") == first


def test_redact_hides_tokens_and_relay_keys():
    out = redact({"world": {"factory_token": "abc", "mcp_url": "https://x"}, "note": "swrelay.v1.a.b"})
    assert out["world"]["factory_token"] == "[REDACTED]"
    assert out["world"]["mcp_url"] == "https://x"
    assert "swrelay" not in out["note"]
