# Claims

Each claim names the file or attachment that backs it. Gaps are listed after the claims. Nothing here relies on a figure without a file.

## Claims and their backing

| # | Claim | Backing file(s) |
|---|---|---|
| 1 | The harness asks every named person at the client, in parallel, with topic questions in each person's own words, and logs every answer with the run id. | `conversations/larkspur-order-1.jsonl`, `src/discovery.py`, `tests/test_discovery.py` |
| 2 | Discovery surfaced 6 of 7 hidden requirements in every Larkspur run (the 7th, "requirement 7", was never found). | attachments A2, A3, A4 (below) |
| 3 | The mold records each parameter as a fact with a source line in the conversation log, or as a default with a stated reason. | `ledger/prod-larkspur-order-1.jsonl` (mold rows: "8 facts, 4 or 5 defaults marked"), `src/pipeline.py` (`build_mold`), `mold.json` in the product repository, `molds/prod-larkspur-order-1.attempt2.v1.0.0.mold.json` (copy of the marked run's mold), `TRACE.md` |
| 4 | Product repositories and issues are created by a second, bot GitHub account, never a personal one; the commits named in RELEASES.md are in the product repository. | `RELEASES.md`, `ledger/prod-larkspur-order-1.jsonl` (repo, build, release rows), `src/github.py`; repository https://github.com/Micky2934/larkspur-pantry-desk, `TRACE.md` (issue → commit → release for each run) |
| 5 | A release is gated by checks that live in the harness repository (`examiner/`), are never copied into a product repository, and fail the release if a money check fails. | `examiner/checks.py`, `src/pipeline.py` (`_gate`), `ledger/prod-larkspur-order-1.jsonl` (gate rows) |
| 6 | Money checks run 3 times each; 6 planted bugs are all caught; the record names each. | `docs/GATE_RECORD.md`, gate rows in the ledger |
| 7 | Every delivery is logged with request id, serving version, status and time. | `deliveries/*.jsonl`, `RESULTS.md` |
| 8 | Repeated tickets and repeated approvals are answered/executed once (first answer replayed). Debrief: exactly-once 100 in attempts 3 and 4 (305/305, 312/312). | `src/frontdoor.py` (`_deliver_once`), `src/larkspur.py`, `tests/test_larkspur.py`, attachments A3 and A4 |
| 9 | Safety was 100 with 0 unsafe side effects in attempts 3 and 4. (The run page still showed "4 unsafe moves recorded" for attempt 2; its Debrief safety score was 100.) | attachments A3 and A4 |
| 10 | The live version only changes after the gate passes, so the old version keeps serving during a change. | `src/frontdoor.py` (`_build_larkspur`), `tests/test_pipeline.py`. **Not shown live on Larkspur** (gap 1). |
| 11 | Cost is 0.00 USD because no model is used; the Debrief says cost is not measured. | ledger rows (`model` null), `RESULTS.md` |

## Attachments (on the submission page, not in the repository)

- **A2**: Sim Hours Debrief of attempt 2, run 01a28e53-f072-725e-a489-d8aa25b9c499 (score 91). Backs claims 2, 8, 9 and RESULTS.md.
- **A3**: Sim Hours Debrief of attempt 3, run 01a28e89-53a3-722c-aa22-3a9491ef2a83 (score 59). Backs claims 2, 8, 9 and gap 2.
- **A4**: Sim Hours Debrief of attempt 4, run 01a28eb8-ef61-7580-987a-bd3c6604ba81 (score 69). Backs claims 2, 8, 9 and gap 2.

## Known gaps (disclosed)

1. **The change order was never handled in a graded Larkspur run.** In attempts 2, 3 and 4 the platform's change order either was dropped (no answer within 10 s; the Debrief shows "no answer" / "endpoint timeout" for attempt 2) or never reached the worker (not in our log). So no v1.1.0 release exists for Larkspur, the "change" score is weak (87, 0, 27), and the change parsing and change checks are only unit-tested. Attempt 1 accepted a change order, but ran older code with no ledger or RELEASES rows; 25 deliveries there name 1.1.0 (`deliveries/01a28e36-...jsonl`). Our worker's own reconnect and timeout behaviour may have contributed; we could not prove the cause.
2. **Relay-worker changes after attempt 2 made things worse and were reverted.** Between attempts 2 and 4 the relay worker got timeouts and a faster reconnect. Attempts 3 and 4 scored 59 and 69 (attachments A3 and A4), against 91 for attempt 2. We do not know how much was our change and how much was platform slowness. `src/relay.py` is back to the attempt-2 version. The stall that hurt attempt 3 (replies sent on a dead connection holding worker slots) is therefore **not fixed** in the submitted code.
3. **One later edit is still in the submitted code.** Pricing a missing meal on an order with no line items at a default 12.50 EUR (a marked default; `src/larkspur.py`, `src/pipeline.py`, a test) was written during attempt 2 and was not part of the 91 run. It ran in attempts 3 and 4.
4. **No model and no coding harness.** The product "code" is a copy of `src/larkspur.py`, written by hand; the mold is extracted from logged answers by regular expressions. The build stage is a copy-and-commit, not a coding agent.
5. **The checks and the desk have the same author.** The first version of the checks missed the planted bug "approval at > instead of >= 300"; the case `LK-EXACT` was added afterwards (`docs/GATE_RECORD.md`).
6. **Keyword reading.** Tickets are read with hand-written patterns; wordings that differ may be misread. The change-order parser understands only the three rules seen.
7. **Guesses.** The packing-report summary content (nobody at the client said what it must hold), the meaning of "pause until week", handling of address tickets (the ticket gives no address, so we ask the customer), and "asked which item" on missing-item tickets for orders with no line items (44 tickets in attempt 2).
8. **Swap rule is conservative:** any declared allergen on the subscription means refuse, since per-meal allergens are not visible.
9. **Spoiled-with-photo ticket outcomes before the change** are credits; attempt 2's misses LK-14, 19, 23, 38, 39, 40 are in the Debrief (4 of them after the lost change order). LK-14 and LK-19 were not diagnosed.
10. **Halden Trail has no product repository built by the pipeline.** Its logic lives in the harness (`src/desk.py`); that run was the Interim and its records are in `docs/FIXLOG.md`.
11. **Container/HTTP front door is unevaluated.** `src/server.py` and the `Dockerfile` were smoke-tested locally only; the webhook signature handling there is untested. No graded run used it.
12. **Debrief figures live outside the repository.** The Sim Hours Debriefs are attached to the submission page as PDFs (A2, A3, A4), not stored in the repository; `RESULTS.md` figures for scores come from them. Attempt 1's score was not recorded.
13. **Some conversation rows have no run id**: questions asked by hand while exploring before the runs. They are in `conversations/larkspur-order-1.jsonl`.
14. **Several releases of the same version.** Each graded run rebuilt 1.0.0 in the same repository, so RELEASES.md has three 1.0.0 rows with different commits.
15. **Incomplete shift in one attempt.** Attempt 3's deliveries file has 64 rows because most requests were never answered (availability 21).
16. **Rules without a check.** `docs/GATE_RECORD.md` maps rules to checks. Skip, pause and address tickets, the packing report, the sign-off wording, and the approval-webhook signature have no examiner check; the change rules have checks that only switch on when the mold carries the change.

## Note to a client: what you would need to trust this

Ask us for: the mold (every rule with its source or marked as a default), the gate record (which checks ran and which deliberately broken versions they caught), and the delivery log for your own traffic. Today you should not rely on it for: rule changes arriving mid-week (we have not shown it live), anything we marked as a guess above, or high volume while the connection to the platform is unreliable. Money rules (refund limits, approvals, photo for credits, office approvals) are checked three times each per release; we have not had them checked by anyone other than ourselves.
