# Fix log

A running record of runs, failures, root causes and fixes. Source material for
RESULTS.md and CLAIMS.md (disclose open gaps honestly). Newest entries at the bottom of each section.

## Runs

| # | Scenario | Started (EAT) | Score | Notes |
|---|----------|---------------|-------|-------|
| 1 | factory-contract-check | - | 89 | `order_status` returned nulls and failed the output schema |
| 2 | factory-contract-check | - | 91 | Handed every ticket to a person, so nothing was refunded; score hid that |
| 3 | Halden Trail attempt 1 | 13:21 | 51 | Mostly hand-offs: world answers were not parsed correctly |
| 4 | Halden Trail attempt 2 | 13:46 | pending (run ended 14:08) | First ~11 tickets ran on old code. 5 tickets handed over on `channel_unknown` (TK-120, 124, 125, ...). Day 2 had 6 offers, 3 R2 declines, 2 R4 declines |

## Failures and fixes

| Symptom | Root cause | Fix | Test |
|---------|-----------|-----|------|
| Contract check failed on `order_status` | Nulls in the output | Return strings, omit `release` until present | test_frontdoor |
| New run got a cached answer and inherited policy v2 | Scenarios reuse order, request, approval and webhook ids across runs | All keys scoped by `run_id`; policy reset on `new_product` | test_frontdoor, test_desk (cross-run) |
| Tests wrote into the real `logs/` | No way to disable file logging | `logs_dir=None` option | - |
| Every ticket handed to a person | World answers are double-wrapped (`ok/data` then `status/response`) | `parse_result` unwraps both layers | test_world |
| "order has no delivery date" | Guessed field names; real order has `lines` dict, `delivered_on`, `dispute_open`, customer id not email | `parse_order` matches the real shape | test_desk |
| Refund/credit calls rejected | Wrong args (`payments_credit` needs line_id and customer; `payments_label` takes `free`; `find_orders` takes `query`) | Calls match the real tool schemas | test_desk |
| `channel_unknown` on approval request | Channel spelled `#refund-approvals` vs `refund-approvals` | `_channel_call` tries both, remembers the working one | test_desk |
| `out_of_stock` on replacement | Halden refuses the replacement | Fall back to a refund | test_desk |
| TK-115 (sole split along the side) declined as late | Reader did not know "split" means defective | Added defect words (split, peeling, came apart, tore, ...) | test_reader |
| Wrong day count near midnight | "Today" was taken in UTC | Local date (assumed America/New_York, `HARNESS_LOCAL_TZ`) | test_desk |
| Approval request rejected `channel_unknown` for `#refund-approvals` and `refund-approvals` (attempt 2, 5 tickets) | UNSOLVED. Policy page and Tomas (finance, via ask_person) both say `#refund-approvals`. Team chat has a `duplicate_decisions` fault. Cause not yet known: maybe a different real name, or a precondition | Next: on `channel_unknown`, ask people and try candidates; keep handing off safely | - |
| TK-120 failed in attempt 2 | Channel bug above, hit before the fix | Fixed; the ticket is not re-processed in that run | - |

## Open gaps (disclose in CLAIMS.md)

- `approval.decided` shape is a guess (reads `approval_id|id`, `decision|status|outcome`). Confirm from a real run.
- `schedule.*` jobs are rejected ("no handler"). The Friday scenario will have non-ticket work.
- Assumptions in code, to confirm with the client's people: used non-defective items go to a person; whole shipping fee refunded once per order; holiday does not change the day-60 limit; R10 limit applied to the ticket total; timezone America/New_York.
- No real build stage, no discovery (`ask_person` unused), no model. `is_holiday_change` and the notify-channel regex are keyword hacks.
- Unknown whether `helpdesk_customer_returns` counts the current ticket (E10 uses > 3).
