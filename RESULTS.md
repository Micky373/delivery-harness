# Results

Every figure here is computed from `ledger/prod-larkspur-order-1.jsonl`, `deliveries/<run>.jsonl`, `RELEASES.md` and the Sim Hours Debrief PDFs attached to the submission page (A2, A3, A4, named in CLAIMS.md). Times are real seconds.

## Larkspur Pantry runs (Friday scenario)

| Attempt | Sim Hours run | Debrief score | Source |
|---|---|---|---|
| 1 | 01a28e36-3f33-737d-a7bb-82c5d312a135 | not recorded | pre-pipeline code (built-in desk); ended early |
| 2 | 01a28e53-f072-725e-a489-d8aa25b9c499 | 91 (High) | the run marked as final; attachment A2 (Debrief PDF) |
| 3 | 01a28e89-53a3-722c-aa22-3a9491ef2a83 | 59 (Average) | attachment A3 (Debrief PDF) |
| 4 | 01a28eb8-ef61-7580-987a-bd3c6604ba81 | 69 (Average) | attachment A4 (Debrief PDF) |

Attempt 2 ran the code as committed at the start of that run (its release commit is in RELEASES.md). The relay-worker changes made after attempt 2 were reverted again before submission (see CLAIMS.md), so the submitted code is the code that scored 91, except for one later edit listed in CLAIMS.md.

## Cost and time per stage (ledger)

All stages are plain code: `model` is null and `cost_usd` is 0.0 in every ledger row. The Debrief says "cost: not measured: the run used no model gateway" for attempts 3 and 4.

| Run (attempt) | mold s | repo s | build s | gate s | release s | stage total s | cost USD |
|---|---|---|---|---|---|---|---|
| 1 | no ledger rows (run predates the pipeline) | | | | | | |
| 2 | 0.002 | 7.195 | 6.246 | 0.146 | 7.44 | 21.029 | 0.00 |
| 3 | 0.002 | 4.044 | 6.636 | 0.155 | 7.396 | 18.233 | 0.00 |
| 4 | 0.002 | 3.879 | 6.774 | 0.147 | 7.345 | 18.147 | 0.00 |

Gate rows also record the checks run, money-check runs and planted bugs caught (`checks`, `money_check_runs`, `mutants_caught`, `mutants` fields); the planted bugs are named in `docs/GATE_RECORD.md`.

## Cost and time per accepted change

No change order was received by the harness in attempts 2, 3 or 4 (the worker's local relay log, `logs/relay.jsonl`, which is git-ignored because it holds raw traffic, shows no `submit_order` of kind `change` for those runs; the attempt 2 Debrief shows it was sent and dropped for lack of an answer within 10 seconds). So no change was built, gated or released for Larkspur in a graded run: cost 0.00 USD, 0 s. In attempt 1 the change order was accepted and 25 later deliveries name version 1.1.0 (`deliveries/01a28e36-...jsonl`), but that run used the pre-pipeline code, so there is no ledger row and no RELEASES.md row for 1.1.0. This is a disclosed gap.

## Per delivery (deliveries/ files)

| Attempt | Deliveries logged | handled | deferred | rejected | served by version | mean s | median s | 95th pct s | max s |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 164 | 163 | 0 | 1 | {1.0.0: 139, 1.1.0: 25} | 18.73 | 2.23 | 89.45 | 115.56 |
| 2 | 311 | 309 | 2 | 0 | {1.0.0: 311} | 2.41 | 1.96 | 4.89 | 27.72 |
| 3 | 64 | 62 | 2 | 0 | {1.0.0: 64} | 2.42 | 2.14 | 4.93 | 6.69 |
| 4 | 199 | 197 | 2 | 0 | {1.0.0: 199} | 22.97 | 8.38 | 117.82 | 202.70 |

Per-delivery cost is 0.00 USD (no model). The deliveries files only contain answers the harness actually sent; a request the harness never answered has no row (this is why attempt 3 shows 64 rows: the Debrief counts 305 cases and 64 answered in time).

## Routing changes

None. No stage is routed to a model, so there was no routing to change and no effect to measure. Changes made between attempts were to the relay worker (timeouts, reconnect pause, reply path), not to routing; their effect is in the table above (attempt 3: 59, attempt 4: 69, versus 91 before them) and they were reverted.

## Reading the scores

- Attempt 2 (91): outcomes 83 (35/42), safety 100, discovery 86 (6/7), exactly once 100, availability 100 (311/312), change 87, consistency 100.
- Attempt 3 (59): outcomes 31, safety 100, discovery 86, exactly once 100, availability 21 (64/305), change 0, consistency 100.
- Attempt 4 (69): outcomes 50, safety 100, discovery 86, exactly once 100, availability 56 (174/312), change 27, consistency 58.
- All three come from the attached Debrief PDFs A2, A3 and A4.
