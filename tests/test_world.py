"""World client: retries only temporary failures, idempotency keys are stable, tokens stay hidden."""

import asyncio
from contextlib import AsyncExitStack
from types import SimpleNamespace

import pytest

from world import World, WorldError, idem_key, parse_result


def result(**kw):
    return SimpleNamespace(structured_content=kw.get("sc"), content=[], is_error=kw.get("is_error", False))


def ok(data):
    return result(sc={"ok": True, "data": data})


def err(code, message=""):
    return result(sc={"ok": False, "error": {"code": code, "message": message}})


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def call_tool(self, tool, args):
        self.calls.append((tool, args))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def world_with(script, **kw):
    fake = FakeClient(script)

    async def factory():
        return fake, AsyncExitStack()

    async def no_sleep(_):
        return None

    return World("https://w.example/mcp", "SECRET-TOKEN", client_factory=factory, sleep=no_sleep, **kw), fake


def run(coro):
    return asyncio.run(coro)


def test_503_is_retried_until_it_works():
    w, fake = world_with([err("service_unavailable", "503"), err("http_503"), ok({"id": 1})])
    assert run(w.call("helpdesk_get_ticket", {"ticket_id": "t1"})) == {"id": 1}
    assert len(fake.calls) == 3


def test_permanent_error_is_not_retried():
    w, fake = world_with([err("not_found", "no such ticket")])
    with pytest.raises(WorldError) as caught:
        run(w.call("helpdesk_get_ticket", {"ticket_id": "nope"}))
    assert caught.value.code == "not_found" and len(fake.calls) == 1


def test_gives_up_after_max_attempts():
    w, fake = world_with([err("service_unavailable")] * 3, max_attempts=3)
    with pytest.raises(WorldError) as caught:
        run(w.call("helpdesk_reply", {}))
    assert caught.value.transient and len(fake.calls) == 3


def test_dropped_connection_is_retried():
    w, fake = world_with([ConnectionError("reset"), ok({"fine": True})])
    assert run(w.call("view")) == {"fine": True}


def test_key_is_added_to_the_call_not_to_the_callers_dict():
    w, fake = world_with([ok({})])
    args = {"amount": 100}
    run(w.call("payments_refund", args, key="k1"))
    assert fake.calls[0][1] == {"amount": 100, "idempotency_key": "k1"}
    assert args == {"amount": 100}


def test_idem_key_is_stable_and_specific():
    assert idem_key("refund", "t1", "L1") == idem_key("refund", "t1", "L1")
    assert idem_key("refund", "t1", "L1") != idem_key("refund", "t1", "L2")
    assert idem_key("refund", "t1", "L1") != idem_key("credit", "t1", "L1")


def test_parse_result_without_envelope_returns_the_object():
    assert parse_result(result(sc={"a": 1})) == {"a": 1}


def test_token_is_not_in_repr():
    w, _ = world_with([])
    assert "SECRET-TOKEN" not in repr(w)


def test_calls_are_logged_without_the_token(tmp_path):
    log = tmp_path / "calls.jsonl"
    w, _ = world_with([ok({"id": 1})])
    w._log_path = log
    run(w.call("helpdesk_get_ticket", {"ticket_id": "t1"}))
    text = log.read_text()
    assert "helpdesk_get_ticket" in text and "SECRET-TOKEN" not in text


def test_wrapped_world_answers_are_unwrapped():
    wrapped = result(sc={"status": "ok", "replayed": False, "response": {"paid": 1000, "remaining": 1000}, "tool": "payments_get"})
    assert parse_result(wrapped) == {"paid": 1000, "remaining": 1000}


def test_wrapped_error_is_raised_and_a_503_is_treated_as_temporary():
    permanent = result(sc={"status": "error", "code": "exceeds_remaining", "response": {}})
    with pytest.raises(WorldError) as caught:
        parse_result(permanent)
    assert caught.value.code == "exceeds_remaining" and not caught.value.transient
    outage = result(sc={"status": "error", "code": "http_503", "response": {"detail": "503 service unavailable"}})
    with pytest.raises(WorldError) as caught:
        parse_result(outage)
    assert caught.value.transient


def test_double_wrapped_world_answer_is_fully_unwrapped():
    # The real shape: {"ok": true, "data": {"status": "ok", "replayed": false, "response": {...}}}
    real = result(sc={"ok": True, "data": {"status": "ok", "replayed": False, "tool": "payments_get_order",
                                           "response": {"order": {"id": "HO-1", "delivered_on": "2026-12-08"}}}})
    assert parse_result(real) == {"order": {"id": "HO-1", "delivered_on": "2026-12-08"}}


def test_double_wrapped_refusal_raises_with_the_worlds_code():
    refused = result(sc={"ok": True, "data": {"status": "error", "code": "exceeds_remaining", "response": {}}})
    with pytest.raises(WorldError) as caught:
        parse_result(refused)
    assert caught.value.code == "exceeds_remaining" and not caught.value.transient


def test_the_worlds_inner_error_becomes_the_error_code():
    refused = result(sc={"ok": True, "data": {"status": "error", "response": {"error": "out_of_stock"}}})
    with pytest.raises(WorldError) as caught:
        parse_result(refused)
    assert caught.value.code == "out_of_stock" and not caught.value.transient
