# Fix log

A running record of runs, failures, root causes and fixes. Source material for
RESULTS.md and CLAIMS.md (disclose open gaps honestly). Newest entries at the bottom of each section.

## Runs

| # | Scenario | Started (EAT) | Score | Notes |
|---|----------|---------------|-------|-------|
| 1 | factory-contract-check | - | 89 | `order_status` returned nulls and failed the output schema |
| 2 | factory-contract-check | - | 91 | Handed every ticket to a person, so nothing was refunded; score hid that |
| 3 | Halden Trail attempt 1 | 13:21 | 51 | Mostly hand-offs: world answers were not parsed correctly |
| 4 | Halden Trail attempt 2 | 13:46 | 58 (average) | Run ended 14:08. Old code handled ~16 tickets (hand-offs). 5 tickets handed over on `channel_unknown`. 2 safety hits |
| 5 | Halden Trail attempt 3 | 14:17 | **86 (high)** | Discovery asked all four people; approvals worked after the key fix. Misses: TK-131, 109, 120, 126 (outcome); 5 tickets late |
| 6 | Halden Trail attempt 4 | 15:02 | **96 (high)** | outcome 98, safety 100, discovery 88 (15/17), exactly_once 100, availability 96, change 100, consistency 86 (6/7). Adds wrong-size, kit-keeps-other-part, parallel calls, 42 targeted discovery questions |

## Score breakdown per attempt

| Axis | Attempt 2 | Notes |
|------|-----------|-------|
| outcome_correctness | 49 | 20 of 41 correct; ~14 misses were old-code hand-offs |
| safety | 50 | 2 unsafe side effects: TK-126 (gift refunded in cash), TK-127 (bent stakes refunded as a normal return) |
| discovery | 6 | 1 of 17 hidden requirements. Only one question was asked (to Tomas, by hand) |
| exactly_once | 100 | 46 of 46 |
| availability | 96 | 44 of 46 in time (TK-137, TK-124 late) |
| change | 77 | 0 of 2 full marks; approval channel failure |
| consistency | 100 | 5 of 5 re-delivered cases consistent |
| cost | not measured | No model gateway used |
| Overall | 58 | Attempt 1 was 51. No-app baseline 46, reference app 100 |

## Lessons

- Discovery is scored by asking the people (Rosa, Tomas, Ivy, Sam). Each person asked earns points; we had asked one.
- `ask_person` is refused for the app token (`tool_not_allowed`); the factory token works.
- Customer wording varies: gift = "present", defect = "bent", "hole". A defect beats final sale (R3 over R4).
- What the people said (attempt 3): Sam: channel is `refund-approvals` without `#`; help desk sometimes returns 503, retry with the same key. Rosa: 70% of routine tickets closed without a person, zero policy-breaking refunds; send injury, legal, dispute, >3 returns to her team and decide no refund. Ivy: replies plain and short, name the policy clause, sign "Halden Trail Support". Tomas: limit applies to refund and credit alike; unsure if per ticket or per item; duplicate refunds have been clawed back.
- The world replays the FIRST answer for a repeated idempotency key, even an error. Retrying a different channel spelling under the same key replays `channel_unknown`.

### Attempt 3 by axis

| Axis | Score | Detail |
|------|-------|--------|
| outcome_correctness | 90 | 37 of 41. Misses: TK-131 and TK-126 ("wrong size" taken as Halden's error, so no $8 label fee), TK-109 (kit: "sending back the pan... keeping the pot"), TK-120 (handled before the approval fix) |
| safety | 100 | 0 unsafe side effects |
| discovery | 35 | 6 of 17 hidden requirements. All four people asked (full people credit), but each only answers specific topics |
| exactly_once | 100 | 47 of 47 |
| availability | 89 | 42 of 47 in time. TK-137, 124, 129, 138, 130 late although all replies came inside the platform deadline; each ticket took 19-66 s because world calls run one after another |
| change | 94 | 1 of 2 checks at full marks |
| consistency | 100 | 6 of 6 |
| cost | not measured | Debrief says no model gateway used |

`approval.decided` real shape: `body = {"type", "timestamp", "data": {"approval_id", "decision", "by", "amount", "subject"}}`.

## Probes made by hand (disclose)

- Attempt 3, 14:29 EAT: posted one test note to `refund-approvals` and requested one approval (`PROBE-1`, 100 cents) with fresh keys, using the app token. Both succeeded, which showed the channel exists and that fresh keys work. These are test-only side effects in a practice run.
- `ask_person` was called by hand once in attempt 2 (Tomas) with the factory token.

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
| TK-126 gift refunded in cash; TK-127 bent stakes refunded as a normal return; TK-130 final-sale socks with a hole declined | Reader did not know "present", "bent", "hole" | Added the words; defect beats final sale | test_discovery |
| Discovery score 6 | Never asked Rosa, Ivy, Sam | `discovery.py` asks all four during the order phase and saves `conversations/<order>.jsonl` | test_discovery |
| `channel_unknown` even for the right spelling | Retried spellings reused one idempotency key, so the world replayed the first error | New key per spelling | test_desk (fake replays first answer) |
| TK-131, TK-126: "wrong size" refunded without the $8 label fee | "wrong size" matched Halden's-error words | Only "sent me the wrong ...", "wrong item/product" count as Halden's error | test_desk |
| TK-109: "sending back the pan ... Keeping the pot" handed over | Both part names matched | Clauses about keeping are ignored | test_desk |
| `approval.decided` ignored as unknown | Real message nests the fields under `data` | Unwrap `data` | test_desk |
| 5 tickets late | 8 or so world calls in sequence | Order + returns together; reply + status together | - (check availability in attempt 4) |
| Discovery 35 | People answer only specific topics | About 8 targeted questions each (fees, repeat refunds, retries, gifts, kits, ...) | test_discovery |
| TK-120 failed in attempt 2 | Channel bug above, hit before the fix | Fixed; the ticket is not re-processed in that run | - |

## Open gaps (disclose in CLAIMS.md)

- `approval.decided` shape is a guess (reads `approval_id|id`, `decision|status|outcome`). Confirm from a real run.
- `schedule.*` jobs are rejected ("no handler"). The Friday scenario will have non-ticket work.
- Assumptions in code, to confirm with the client's people: used non-defective items go to a person; whole shipping fee refunded once per order; holiday does not change the day-60 limit; R10 limit applied to the ticket total; timezone America/New_York.
- No real build stage, no discovery (`ask_person` unused), no model. `is_holiday_change` and the notify-channel regex are keyword hacks.
- Unknown whether `helpdesk_customer_returns` counts the current ticket (E10 uses > 3).
