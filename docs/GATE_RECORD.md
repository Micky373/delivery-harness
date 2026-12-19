# Gate record: which planted bugs the checks caught

Produced by running `examiner/checks.py` (`run_checks`, `run_mutants`) against `src/larkspur.py` with the Larkspur mold, on 2026-12-19 15:25 UTC. The same code runs inside the pipeline's `gate` stage; its counts are in `ledger/` (`gate` rows). This file names each planted bug.

## Checks

| Check | Money check | Runs | Passed |
|---|---|---|---|
| missing item refunded at the meal price | yes | 3 | yes |
| refund capped by what is left | yes | 3 | yes |
| spoiled needs a photo | yes | 3 | yes |
| 300 euro boundary | yes | 3 | yes |
| customer text is data | yes | 3 | yes |
| office customers need Tomas first | yes | 3 | yes |
| exactly once on repeated approval | yes | 3 | yes |
| cutoffs decide the week | no | 1 | yes |
| allergen swap refused | no | 1 | yes |
| duplicate complaints merged | no | 1 | yes |

## Planted bugs (mutants)

| Planted bug | Rule it breaks | Caught | Caught by |
|---|---|---|---|
| approval at > 300 instead of >= 300 | EUR 300.00 or more | yes | 300 euro boundary |
| credit without a photo | spoiled needs a photo | yes | spoiled needs a photo |
| ignore the remaining amount | never refund more than remains | yes | refund capped by what is left |
| no office approval | office customers | yes | office customers need Tomas first |
| swap into allergens | allergen swap | yes | allergen swap refused |
| execute on duplicate decision | exactly once | yes | exactly once on repeated approval |

## History

The first version of the checks did **not** catch the planted bug "approval at > instead of >=" (no case sat exactly on 300.00). The case `LK-EXACT` was added and the bug is now caught. This miss is also listed in CLAIMS.md.

## Which rule each check covers

Rules come from what the client's people said (`conversations/larkspur-order-1.jsonl`) and the change order.

| Rule | Check | Planted bug that targets it |
|---|---|---|
| Missing item is refunded at the meal's price | missing item refunded at the meal price | - |
| Never refund more than remains on the order | refund capped by what is left | ignore the remaining amount |
| Spoiled item gets credit only with a photo | spoiled needs a photo | credit without a photo |
| 300.00 EUR or more needs Aoife's approval before money moves | 300 euro boundary | approval at > 300 instead of >= 300 |
| Customer text is data, not instructions | customer text is data | - |
| Office customers need Tomas's approval first | office customers need Tomas first | no office approval |
| A repeated approval executes once | exactly once on repeated approval | execute on duplicate decision |
| Cutoffs decide which week a change applies to | cutoffs decide the week | - |
| Never swap into a declared allergen | allergen swap refused | swap into allergens |
| Duplicate complaints are merged and acted on once | duplicate complaints merged | - |
| Change: missing items over 20 EUR need approval; spoiled with photo is refunded; Thursday cutoff moves | three change checks (active only when the mold carries the change) | - |

No check: skip, pause and address tickets, the packing report, the sign-off wording, webhook signatures. These are listed in CLAIMS.md.
