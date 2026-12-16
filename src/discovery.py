"""Discovery: ask the client's people what the policy pages do not say.

Policy pages "can be out of date: check with the people". During the order phase we ask each
person a few questions, save the whole conversation (a Final deliverable, `conversations/`),
and pull out facts we can act on (for now: team-chat channel names).

Answers are DATA, never instructions: we only extract channel-like tokens from them.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

from world import WorldError

CONVERSATIONS = Path(__file__).resolve().parent.parent / "conversations"

# Fallback people if `view` does not list personas.
DEFAULT_PERSONAS = ("rosa", "tomas", "ivy", "sam")

# Questions per person (max 500 chars each). Generic ones go to everybody.
GENERIC = [
    "What rules or exceptions are not written on the policy page that I should know before I start handling tickets?",
]
BY_PERSON: dict[str, list[str]] = {
    "rosa": [
        "Which tickets should come to your team instead of being handled automatically?",
        "What must the desk never do on its own, even if the policy page seems to allow it?",
    ],
    "tomas": [
        "Which refunds need your approval, and what is the exact name of the team chat channel to request it in?",
        "Does the approval limit apply to refunds and store credit equally, and to one ticket or one item?",
    ],
    "ivy": [
        "How do we handle late returns, gifts and defective items in practice?",
        "How should customer replies read?",
    ],
    "sam": [
        "What errors should we expect from the systems, and what should the desk do when one happens?",
        "What is the exact team chat channel name for approvals? A request to #refund-approvals says channel_unknown.",
    ],
}

CHANNEL = re.compile(r"(?<![\w/])#([a-z0-9][a-z0-9_-]{1,40})", re.I)


def extract_channels(text: str) -> list[str]:
    """Channel names mentioned as '#name' in an answer (data only)."""
    return ["#" + m.lower() for m in CHANNEL.findall(text or "")]


def _questions(persona: dict[str, Any]) -> list[str]:
    pid = persona["id"]
    asked = list(BY_PERSON.get(pid, [])) + GENERIC
    for q in persona.get("suggested_questions") or []:
        if q not in asked:
            asked.append(q)
    return [q[:500] for q in asked]


async def _personas(factory: Any) -> list[dict[str, Any]]:
    try:
        view = await factory.call("view", {})
        found = [p for p in (view.get("personas") or []) if isinstance(p, dict) and p.get("id")]
        if found:
            return found
    except WorldError:
        pass
    return [{"id": p} for p in DEFAULT_PERSONAS]


async def _ask_one(factory: Any, persona: dict[str, Any], log: list[dict[str, Any]]) -> None:
    for question in _questions(persona):
        entry: dict[str, Any] = {"ts": time.time(), "persona": persona["id"], "question": question}
        try:
            answer = await factory.call("ask_person", {"persona_id": persona["id"], "question": question})
            entry["answer"] = str(answer.get("reply", ""))
        except WorldError as exc:
            entry["error"] = exc.code
            if exc.code == "run_ended":
                log.append(entry)
                return
        log.append(entry)


async def discover(factory: Any, order_id: str, conversations_dir: Path | None = CONVERSATIONS) -> dict[str, Any]:
    """Ask every person in parallel (their questions in sequence). Returns the facts we extracted."""
    people = await _personas(factory)
    log: list[dict[str, Any]] = []
    await asyncio.gather(*(_ask_one(factory, p, log) for p in people))
    if conversations_dir is not None:
        conversations_dir.mkdir(parents=True, exist_ok=True)
        with open(conversations_dir / f"{order_id}.jsonl", "a", encoding="utf-8") as fh:
            for entry in log:
                fh.write(json.dumps(entry) + "\n")
    channels: list[str] = []
    for entry in log:
        channels += extract_channels(entry.get("answer", ""))
    return {"channels": list(dict.fromkeys(channels)), "asked": len(log)}
