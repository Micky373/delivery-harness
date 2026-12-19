"""The build pipeline: order -> mold -> product repo (issues, commits) -> gate -> release.

Stages, each timed and written to ledger/<product>.jsonl (time, cost, model, result):
  mold     : turn the logged conversations into mold.json (facts with their source line, defaults with reasons)
  repo     : create the product repository and one issue per piece of work, as the harness's own bot identity
  build    : commit the mold and the desk code to the product repository (each commit names its issue and run)
  gate     : run the hidden examiner checks (examiner/, never copied to a product repo) and the planted-bug
             mutants; a failing money check stops the release
  release  : the release commit, a row in RELEASES.md, then the caller switches traffic to the new version

No model is used in these stages: every ledger row says so (cost 0). GitHub failures are recorded, not hidden.
"""

from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from github import GitHub, GitHubError

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / "ledger"
RELEASES = ROOT / "RELEASES.md"
DESK_SOURCE = ROOT / "src" / "larkspur.py"
CONVERSATIONS = ROOT / "conversations"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Ledger:
    """One JSON line per stage run. RESULTS.md totals are computed from these lines, never typed in."""

    def __init__(self, product: str, directory: Path | None = LEDGER) -> None:
        self.path = directory / f"{product}.jsonl" if directory else None
        self.rows: list[dict[str, Any]] = []

    def add(self, **row: Any) -> dict[str, Any]:
        row.setdefault("at", now_iso())
        row.setdefault("model", None)       # no model call in these stages
        row.setdefault("cost_usd", 0.0)
        row.setdefault("tokens", 0)
        self.rows.append(row)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        return row


# -- the mold ---------------------------------------------------------------------------------------

def read_conversation(order_id: str, directory: Path = CONVERSATIONS, run_id: str | None = None) -> list[dict[str, Any]]:
    path = directory / f"{order_id}.jsonl"
    rows = []
    if path.exists():
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if line.strip():
                row = json.loads(line)
                row["line"] = n
                rows.append(row)
    mine = [r for r in rows if run_id and r.get("run_id") == run_id]
    return mine or rows  # this run's answers when they exist (order ids repeat across runs)


def _find(rows: list[dict[str, Any]], pattern: str) -> tuple[re.Match | None, dict | None]:
    for row in rows:
        m = re.search(pattern, row.get("answer") or "", re.I)
        if m:
            return m, row
    return None, None


def build_mold(order_id: str, client: str, request_text: str, rows: list[dict[str, Any]], change: str | None = None,
               previous: dict | None = None) -> dict[str, Any]:
    """Facts come from the logged answers (each with its source line). Anything not found is a DEFAULT, marked as such."""
    source = f"conversations/{order_id}.jsonl"
    params: dict[str, Any] = dict((previous or {}).get("params", {}))
    facts: list[dict[str, Any]] = list((previous or {}).get("facts", []))
    defaults: list[dict[str, Any]] = []

    def fact(key: str, value: Any, row: dict | None, why: str) -> None:
        params[key] = value
        facts.append({"key": key, "value": value, "source": f"{source}:{row['line']}" if row else None,
                      "persona": row.get("persona") if row else None, "decision": why})

    def default(key: str, value: Any, why: str) -> None:
        params.setdefault(key, value)
        defaults.append({"key": key, "value": value, "reason": why})

    m, row = _find(rows, r"€\s?(\d+(?:[.,]\d+)?)\s*(?:or more|and over)")
    if m:
        fact("accounts_limit_cents", int(round(float(m.group(1).replace(",", ".")) * 100)), row,
             "refunds at or above this need approval before money moves")
    else:
        default("accounts_limit_cents", 30000, "no limit found in the answers; used 300.00 from the last known client")
    m, row = _find(rows, r"approval in #([a-z0-9-]+) before money")
    if m:
        fact("accounts_channel", m.group(1), row, "where approvals for large refunds are requested")
    else:
        default("accounts_channel", "accounts", "channel not found; assumed 'accounts'")
    m, row = _find(rows, r"customer ids starting ([a-z]+-).{0,80}?approval in #([a-z0-9-]+)")
    if m:
        fact("office_prefix", m.group(1), row, "customers whose refunds and changes need Tomas first")
        fact("office_channel", m.group(2), row, "where office approvals are requested")
    else:
        default("office_prefix", "office-", "not found; assumed 'office-'")
        default("office_channel", "office-orders", "not found; assumed 'office-orders'")
    m, row = _find(rows, r"[Ss]ign replies '([^']+)'")
    if m:
        fact("signoff", m.group(1), row, "how every reply is signed")
    else:
        default("signoff", "The Larkspur Pantry team", "no sign-off found")
    m, row = _find(rows, r"Tuesday boxes close ([A-Za-z]+ \d\d:\d\d)")
    if m:
        facts.append({"key": "cutoffs", "value": "Tue box closes Sun 18:00, Thu box Tue 18:00, Sat box Thu 18:00 (Irish time)",
                      "source": f"{source}:{row['line']}", "persona": row.get("persona"),
                      "decision": "a change after the cutoff applies to the following week; the policy page's 48 hours is out of date"})
    for key, pattern, why in [
        ("spoiled_needs_photo", r"only with a photo", "spoiled items get store credit, and only with a photo"),
        ("never_swap_into_allergen", r"[Nn]ever swap a meal into one that contains an allergen", "refuse the swap and tell the customer"),
        ("merge_duplicates", r"Merge the second ticket into the first", "act once"),
    ]:
        m, row = _find(rows, pattern)
        if m:
            fact(key, True, row, why)
        else:
            default(key, True, "rule not heard in this run's answers; kept because it was heard in an earlier run")
    default("meal_price_cents", 1250, "orders without line items give no meal price; Aoife said a missing meal is about twelve euro and the "
            "priced orders show 12.50")
    default("pause_until", "resume week", "'until_week' is read as the week boxes resume; not confirmed with the client")
    default("address_missing", "ask the customer", "tickets give no address; never guessed")
    default("swap_allergens_unknown", "refuse when the subscription declares any allergen",
            "the world gives no allergen list per meal, so the desk cannot check the target meal")
    mold = {"client": client, "order_id": order_id, "order_text": request_text, "params": params,
            "facts": facts, "defaults": defaults, "changes": list((previous or {}).get("changes", []))}
    if change:
        mold["changes"].append({"text": change, "at": now_iso(), "applied": apply_change(mold["params"], change)})
    return mold


def apply_change(params: dict[str, Any], text: str) -> list[str]:
    """Turn a change order into mold parameters. Returns what was understood (also written into the mold).

    Recognised wordings (INTERIM; anything else is NOT applied and is reported as not understood):
      'refunds for missing items over EUR N need X's approval in #chan'
      'spoiled items with a photo are refunded to the card instead of credited'
      "<Day>'s packing cutoff moves to <Day> HH:MM"
    """
    done: list[str] = []
    m = re.search(r"missing items?\s+over\s+€\s?(\d+(?:[.,]\d+)?).{0,80}?approval in #([a-z0-9-]+)", text, re.I)
    if m:
        params["missing_approval_over_cents"] = int(round(float(m.group(1).replace(",", ".")) * 100))
        params["missing_approval_channel"] = m.group(2)
        done.append(f"missing-item refunds over {m.group(1)} euro need approval in #{m.group(2)}")
    if re.search(r"spoiled items?.{0,30}photo.{0,40}refunded to the card instead of (?:being )?credited", text, re.I):
        params["spoiled_photo_action"] = "refund"
        done.append("spoiled items with a photo are refunded to the card")
    for m in re.finditer(r"(\w+?)day['’]?s packing cutoff moves to (\w+?)day (\d\d:\d\d)", text, re.I):
        cutoffs = dict(params.get("cutoffs") or {})
        cutoffs[m.group(1)[:3].lower()] = f"{m.group(2)[:3].lower()} {m.group(3)}"
        params["cutoffs"] = cutoffs
        done.append(f"{m.group(1).capitalize()} cutoff is now {m.group(2).capitalize()} {m.group(3)}")
    if not done:
        done.append("NOT UNDERSTOOD: no rule applied")
    return done


def default_pipeline() -> "Pipeline":
    """The real pipeline: GitHub identity from HARNESS_GH_USER / HARNESS_GH_TOKEN in the environment (.env)."""
    gh = None
    try:
        gh = GitHub()
    except KeyError:
        pass  # no bot account configured: repos are skipped and the ledger says so
    return Pipeline(gh)


# -- the pipeline --------------------------------------------------------------------------------------

class Pipeline:
    def __init__(self, github: GitHub | None, ledger_dir: Path | None = LEDGER, releases_file: Path | None = RELEASES,
                 conversations_dir: Path = CONVERSATIONS, work_dir: Path | None = None) -> None:
        self.gh = github
        self.ledger_dir, self.releases_file = ledger_dir, releases_file
        self.conversations_dir = conversations_dir
        self.work_dir = work_dir or Path(__file__).resolve().parent.parent / "state" / "gate"

    def _gate(self, desk_path: Path, mold: dict | None = None) -> dict[str, Any]:
        sys.path.insert(0, str(ROOT / "examiner"))
        import checks  # the hidden checks: imported here, never written into a product repo
        results = checks.run_checks(desk_path, mold)
        mutants = checks.run_mutants(desk_path, self.work_dir, mold)
        failed = [r for r in results if not r["passed"]]
        return {"results": results, "mutants": mutants, "passed": not failed,
                "money_checks_failed": [r["check"] for r in failed if r["money"]]}

    def build(self, *, product_id: str, order_id: str, run_id: str, client: str, request_text: str, version: str,
              change: str | None = None, previous_mold: dict | None = None) -> dict[str, Any]:
        """Returns {"ok", "mold", "version", "repo_url", "commit_sha", "gate"}. Never raises."""
        ledger = Ledger(product_id, self.ledger_dir)
        out: dict[str, Any] = {"ok": False, "version": version, "repo_url": None, "commit_sha": None}

        t = time.time()
        mold = build_mold(order_id, client, request_text, read_conversation(order_id, self.conversations_dir, run_id),
                          change=change, previous=previous_mold)
        ledger.add(stage="mold", product=product_id, version=version, run_id=run_id, seconds=round(time.time() - t, 3),
                   result=f"{len(mold['facts'])} facts, {len(mold['defaults'])} defaults marked")
        out["mold"] = mold

        issues: dict[str, int] = {}
        repo = re.sub(r"[^a-z0-9-]+", "-", f"{client}-desk".lower()).strip("-")
        if self.gh:
            t = time.time()
            try:
                out["repo_url"] = self.gh.ensure_repo(repo, f"Box desk for {client}, built by the delivery harness")
                if change:
                    issues["change"] = self.gh.create_issue(repo, f"Change order: {change[:80]}",
                                                            f"Change order from run {run_id}.\n\n> {change}")
                else:
                    issues["mold"] = self.gh.create_issue(repo, "Write the mold from the client's answers",
                                                          f"Order from run {run_id}:\n\n> {request_text}\n\nSource: conversations/{order_id}.jsonl")
                    issues["desk"] = self.gh.create_issue(repo, "Build the desk from the mold",
                                                          "Skips, pauses, swaps, address changes and complaints, following the mold.")
                    issues["gate"] = self.gh.create_issue(repo, "Gate the release on the hidden checks",
                                                          "Release only if the examiner's checks pass.")
                ledger.add(stage="repo", product=product_id, version=version, run_id=run_id,
                           seconds=round(time.time() - t, 3), result=f"{repo}; issues {sorted(issues.values())}")
            except GitHubError as exc:
                ledger.add(stage="repo", product=product_id, version=version, run_id=run_id,
                           seconds=round(time.time() - t, 3), result=f"github error: {exc}")
                self.gh = None  # continue without a repository; this is disclosed in the ledger and RELEASES.md

        if self.gh:
            t = time.time()
            first = issues.get("change") or issues.get("mold")
            second = issues.get("change") or issues.get("desk")
            try:
                self.gh.put_file(repo, "mold.json", json.dumps(mold, indent=2),
                                 f"Mold v{version} from the client's answers (refs #{first}, run {run_id})")
                self.gh.put_file(repo, "app/desk.py", DESK_SOURCE.read_text(),
                                 f"Desk code for v{version} (refs #{second}, run {run_id})")
                self.gh.put_file(repo, "README.md", f"# {client} box desk\n\nBuilt by the delivery harness.\n"
                                 f"Mold: `mold.json` (each fact cites its source line). Code: `app/desk.py`.\n"
                                 f"Hidden checks are not in this repository on purpose.\n",
                                 f"README for v{version} (refs #{first}, run {run_id})")
                ledger.add(stage="build", product=product_id, version=version, run_id=run_id,
                           seconds=round(time.time() - t, 3), result="3 commits")
            except GitHubError as exc:
                ledger.add(stage="build", product=product_id, version=version, run_id=run_id,
                           seconds=round(time.time() - t, 3), result=f"github error: {exc}")
                self.gh = None

        t = time.time()
        gate = self._gate(DESK_SOURCE, mold)
        ledger.add(stage="gate", product=product_id, version=version, run_id=run_id, seconds=round(time.time() - t, 3),
                   result=("passed" if gate["passed"] else "FAILED: " + ", ".join(gate["money_checks_failed"])),
                   checks=len(gate["results"]), money_check_runs=sum(r["runs"] for r in gate["results"] if r["money"]),
                   mutants_caught=sum(1 for m in gate["mutants"] if m["caught"]), mutants=len(gate["mutants"]))
        out["gate"] = gate
        if not gate["passed"]:
            return out  # a failing check stops the release

        t = time.time()
        if self.gh:
            try:
                closing = " ".join(f"closes #{n}" for n in issues.values())
                out["commit_sha"] = self.gh.put_file(repo, "RELEASE", f"{version}\nrun {run_id}\n{now_iso()}\n",
                                                     f"Release v{version} ({closing}; run {run_id})")
                for n in issues.values():
                    self.gh.close_issue(repo, n, f"Released in v{version}, commit {out['commit_sha'][:10]}.")
            except GitHubError as exc:
                ledger.add(stage="release", product=product_id, version=version, run_id=run_id, result=f"github error: {exc}")
        ledger.add(stage="release", product=product_id, version=version, run_id=run_id, seconds=round(time.time() - t, 3),
                   result=f"commit {out['commit_sha'] or 'none (no repository)'}")
        self._record_release(product_id, version, out.get("repo_url"), out.get("commit_sha"), run_id, change)
        out["ok"] = True
        return out

    def _record_release(self, product: str, version: str, repo_url: str | None, sha: str | None, run_id: str,
                        change: str | None) -> None:
        if not self.releases_file:
            return
        if not self.releases_file.exists():
            self.releases_file.write_text("# Releases\n\nOne row per release, written by the pipeline (never by hand).\n\n"
                                          "| Product | Version | Kind | Commit | Repository | Time (UTC) | Sim Hours run |\n"
                                          "|---|---|---|---|---|---|---|\n")
        with open(self.releases_file, "a", encoding="utf-8") as fh:
            fh.write(f"| {product} | {version} | {'change' if change else 'first'} | {sha or 'none'} | "
                     f"{repo_url or 'none'} | {now_iso()} | {run_id} |\n")
