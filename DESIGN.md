# Design

How the harness turns a client order into a running, gated product and keeps it running.
Figures live in RESULTS.md and the ledger; this page only says how things work.

## Front door
`src/frontdoor.py` implements the factory contract (`describe`, `submit_order`, `order_status`, `deliver`).
Two transports serve it: `src/relay.py` (a worker that polls the Sim Hours relay; used for every graded run) and
`src/server.py` (an HTTP/MCP server for the container image; not used in a graded run). `submit_order` is answered at
once and is idempotent per order and run; the build runs in the background. `deliver` answers every ticket,
approval and scheduled job from the live version, and remembers the first answer per ticket, so a re-sent ticket under
a new request id gets the same answer (exactly once). Relay hygiene: items are acknowledged on receipt, replies
use the live connection with a timeout and retry, replies never wait in the work queue, and `submit_order` skips the
queue.

## Discovery and the mold
`src/discovery.py` asks every named person in the client's world, in parallel, a general question set plus topic
questions written in each person's own keywords; every answer is logged to `conversations/<order>.jsonl` with the run
id. `pipeline.build_mold` turns the logged answers into the **mold**, a JSON file of parameters (cutoffs, approval
limit, who approves in which channel, sign-off, office-customer rule, meal price). Each parameter is either a fact
with `source: conversations/<file>:<line>` or a **default**, marked as a default with the reason it was chosen. A change
order is applied to the mold by `apply_change` (it understands the rules it recognises and says "NOT UNDERSTOOD"
otherwise). Customer text is treated as data, never as instructions.

## Stages and routing
Per product the pipeline runs: `mold` → `repo` → `build` → `gate` → `release`. Each stage run appends a row to
`ledger/<product>.jsonl` (stage, product, version, run id, seconds, result, model, cost). **No model is routed to
any stage** (every stage is plain code), so there is no routing to change; the ledger records `model: null`.
Why: the desk's rules are deterministic and are checked by the gate; a model would add cost and variance without
adding checked behaviour. The routing field exists so a model could be assigned per stage later.

## Where the checks live, and how builders are kept from them
The hidden checks are in `examiner/` of the **harness** repository: 10 base checks, 3 more that switch on when the
mold carries the change order, money checks run 3 times, and 6 planted bugs (mutants) the checks must catch. The
`build` stage only receives the mold, writes the desk code and commits to the product repository. It never gets the
examiner's files, and the product repository does not contain them. The gate runs the desk against a fake world and
**fails the release** if a money check fails or a planted bug survives. The ledger `gate` row records checks run
and mutants caught. Limit: the same author wrote the desk and the checks (see CLAIMS.md).

## Deployment and traffic channel
The product repository (created by the harness's own bot GitHub account, not a personal account) holds the mold, the
desk code, a README, and the issues and commits that the ledger and RELEASES.md name. The desk code is served inside
the harness process. Traffic arrives through the relay as `deliver` calls (tickets, signed webhooks for approvals and
refund settlement, scheduled jobs). Every delivery is routed by the product's **live version** and logged to
`deliveries/<run>.jsonl` with request id, version, status and time.

## How a change goes live
A `change` order is applied to a copy of the mold, built into version `1.<n>.0`, and gated. **The live version
pointer moves only after the gate passes**, so the old version keeps serving every ticket during the build; a
failed gate leaves the old version live. Then the harness reports the release (`report_change_live`) and appends a
row to RELEASES.md. Each later delivery names the version that served it.
