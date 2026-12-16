"""Read-only status of the newest run, from logs/relay.jsonl. Run:  uv run python src/status.py

Shows the run id, how many deliveries arrived and how we answered, the scenario's newest virtual
date, and how long since the last activity. It prints no tokens and changes nothing.
"""

from __future__ import annotations

import collections
import json
import time
from pathlib import Path

LOG = Path(__file__).resolve().parent.parent / "logs" / "relay.jsonl"


def main() -> None:
    if not LOG.exists():
        raise SystemExit("No logs/relay.jsonl yet: has the worker received anything?")
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    ago = int(time.time() - rows[-1]["ts"])
    items = [r for r in rows if r["event"] == "item" and r["data"].get("run_id")]
    if not items:
        raise SystemExit(f"No run items yet. Last activity {ago}s ago.")
    run_id = items[-1]["data"]["run_id"]
    mine = [r["data"] for r in items if r["data"]["run_id"] == run_id]
    ids = {d["message_id"] for d in mine}

    print(f"run {run_id[:8]}...  | last activity {ago}s ago | {len(mine)} items")
    kinds = collections.Counter(
        (d.get("tool") or d.get("type"), (d.get("args") or {}).get("kind")) for d in mine
    )
    for (tool, kind), n in kinds.items():
        print(f"  {n:3d} x {tool} {kind or ''}")

    answers = collections.Counter()
    for r in rows:
        if r["event"] == "reply" and r["data"]["message_id"] in ids:
            out = r["data"]["args"].get("output") or {}
            answers[(out.get("status") or "n/a", (out.get("summary") or "")[:70])] += 1
    print("how we answered:")
    for (status, summary), n in answers.most_common(8):
        print(f"  {n:3d} x {status}: {summary}")

    dates = [(d.get("args") or {}).get("virtual_now") for d in mine if (d.get("args") or {}).get("virtual_now")]
    if dates:
        print(f"newest virtual_now: {dates[-1]}")
    print("last 3 deliveries:")
    for d in [d for d in mine if d.get("tool") == "deliver"][-3:]:
        a = d["args"]
        print(f"  {a.get('request_id')}  {a.get('kind')}  {a.get('virtual_now')}")


if __name__ == "__main__":
    main()
