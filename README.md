# Delivery harness

A harness that takes an order from a client it has not met, asks the client's people what they know, writes a
**mold** from the answers, makes a **product repository** (as its own bot identity), **gates** a release on hidden
checks, deploys it, and serves live traffic: tickets, approvals, scheduled jobs and a change order mid-shift.

Read next: [DESIGN.md](DESIGN.md) (how it works), [CLAIMS.md](CLAIMS.md) (what we claim, with the file behind each
claim, and the known gaps), [RESULTS.md](RESULTS.md) and [RELEASES.md](RELEASES.md) (figures, computed from the ledger).

## Start it

```bash
uv sync
cp .env.example .env          # then fill in the values below; .env is git-ignored
uv run python src/relay.py    # laptop mode: polls the Sim Hours relay (no public URL needed)
uv run python src/status.py   # read-only summary of the newest run
uv run pytest -q              # the tests (the hidden checks are separate, see DESIGN.md)
```

`.env` holds `SIMHOURS_RELAY_KEY` (relay key), `HARNESS_GH_USER` and `HARNESS_GH_TOKEN` (the **bot** GitHub account that
creates product repositories and issues, never a personal account) and `HARNESS_REPO_URL` (this repository).
Stop the worker as soon as a run ends.

Container mode (not part of the graded runs this week): `docker build --platform linux/amd64 -t delivery-harness .`
runs `src/server.py`, which serves the same front door over HTTP on `$PORT`.

## Registered coding harnesses and models

**None.** Every stage in this version is ordinary code; no coding agent writes the product and no model is called.
Every ledger row says `model: null, cost_usd: 0.0`. The product's desk code (`src/larkspur.py`) was written by hand with
Claude Code helping, and is copied into each product repository by the harness. See CLAIMS.md for what that means.

## Credit and what is ours

Reused (unchanged, installed as dependencies): the MCP Python SDK (`mcp`), `python-dotenv`, `uvicorn`/`starlette`
(through `mcp`), `pytest`. A third-party skill zip (`swan-agent-builder`) was downloaded and read once; no code from it is
used. The Sim Hours contract, relay protocol and world tools are the platform's; we only call them.

Ours: everything under `src/`, `examiner/`, `tests/` and the documents. Marked by area:
`frontdoor.py` (contract tools, routing, versions, deliveries log), `relay.py`/`server.py` (the two transports),
`world.py` (resilient world client), `discovery.py` (asking the people), `pipeline.py` (mold, repo, gate, release, ledger),
`github.py` (bot identity), `larkspur.py` (Larkspur box desk), `desk.py`/`policy.py`/`reader.py` (the earlier Halden Trail
refund desk), `examiner/` (hidden checks and planted bugs).

## Layout

| Path | What |
|---|---|
| `conversations/` | the question-and-answer logs that produced each mold |
| `ledger/` | one JSON line per stage run per product |
| `deliveries/` | one JSON line per delivery served, per Sim Hours run |
| `RELEASES.md` | every release (written by the pipeline) |
| `TRACE.md` | issue → commit → release for each run, read back from the product repository |
| `molds/` | the mold of the marked run, copied from the product repository |
| `docs/FIXLOG.md` | run-by-run record of failures, causes and fixes |
| `examiner/` | the hidden checks; never copied into a product repository |
