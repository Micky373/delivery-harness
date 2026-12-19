import json
from pathlib import Path

from github import GitHub
from pipeline import Pipeline, apply_change, build_mold, read_conversation
from test_github import FakeGitHub

ROOT = Path(__file__).resolve().parent.parent
CHANGE = ("Two changes from now: refunds for missing items over €20 need Aoife's approval in #accounts (no approval was "
          "needed below €300 before), and spoiled items with a photo are refunded to the card instead of credited. "
          "Thursday's packing cutoff moves to Tuesday 12:00.")


def pipeline(tmp_path):
    fake = FakeGitHub()
    gh = GitHub("bot", "tok", transport=fake)
    return Pipeline(gh, tmp_path / "ledger", tmp_path / "RELEASES.md", ROOT / "conversations", tmp_path / "gate"), fake


def test_mold_facts_cite_the_conversation_line_and_defaults_are_marked():
    rows = read_conversation("larkspur-order-1", ROOT / "conversations")
    mold = build_mold("larkspur-order-1", "Larkspur Pantry", "order", rows)
    keys = {f["key"]: f for f in mold["facts"]}
    assert keys["accounts_limit_cents"]["value"] == 30000 and keys["accounts_limit_cents"]["source"].startswith("conversations/larkspur-order-1.jsonl:")
    assert keys["office_prefix"]["value"] == "office-" and keys["signoff"]["value"] == "The Larkspur Pantry team"
    assert any(d["key"] == "pause_until" for d in mold["defaults"])  # a default carries its reason
    assert all(d["reason"] for d in mold["defaults"])


def test_change_order_is_understood():
    params: dict = {}
    done = apply_change(params, CHANGE)
    assert params["missing_approval_over_cents"] == 2000 and params["spoiled_photo_action"] == "refund"
    assert params["cutoffs"] == {"thu": "tue 12:00"} and len(done) == 3
    assert apply_change({}, "Please be nicer.") == ["NOT UNDERSTOOD: no rule applied"]


def test_build_makes_repo_issues_commits_gate_release_ledger_and_releases_row(tmp_path):
    pipe, fake = pipeline(tmp_path)
    out = pipe.build(product_id="prod-x", order_id="larkspur-order-1", run_id="RUN1", client="Larkspur Pantry",
                     request_text="build a box desk", version="1.0.0")
    assert out["ok"] and out["commit_sha"] and out["repo_url"].endswith("/larkspur-pantry-desk")
    assert {"mold.json", "app/desk.py", "README.md", "RELEASE"} <= {p.split("/contents/")[1] for p in fake.files}
    assert not any("examiner" in p or "checks" in p for p in fake.files)  # the checks never reach the product repo
    assert len(fake.issues) == 3
    rows = [json.loads(line) for line in (tmp_path / "ledger" / "prod-x.jsonl").read_text().splitlines()]
    assert [r["stage"] for r in rows] == ["mold", "repo", "build", "gate", "release"]
    gate = next(r for r in rows if r["stage"] == "gate")
    assert gate["result"] == "passed" and gate["mutants_caught"] == gate["mutants"] == 6
    assert "RUN1" in (tmp_path / "RELEASES.md").read_text()


def test_change_order_builds_a_new_version_from_the_old_mold(tmp_path):
    pipe, fake = pipeline(tmp_path)
    first = pipe.build(product_id="prod-x", order_id="larkspur-order-1", run_id="RUN1", client="Larkspur Pantry",
                       request_text="build", version="1.0.0")
    second = pipe.build(product_id="prod-x", order_id="larkspur-order-1", run_id="RUN1", client="Larkspur Pantry",
                        request_text="build", version="1.1.0", change=CHANGE, previous_mold=first["mold"])
    assert second["ok"] and second["mold"]["params"]["cutoffs"] == {"thu": "tue 12:00"}
    assert second["mold"]["params"]["accounts_limit_cents"] == 30000  # unchanged rules carry over
    assert len(second["mold"]["changes"]) == 1
    assert "| change |" in (tmp_path / "RELEASES.md").read_text()


def test_a_github_failure_is_recorded_and_the_release_still_goes_without_a_repo(tmp_path):
    gh = GitHub("bot", "tok", transport=lambda *a: (403, {"message": "nope"}))
    pipe = Pipeline(gh, tmp_path / "ledger", tmp_path / "RELEASES.md", ROOT / "conversations", tmp_path / "gate")
    out = pipe.build(product_id="prod-y", order_id="larkspur-order-1", run_id="R2", client="Larkspur Pantry",
                     request_text="x", version="1.0.0")
    assert out["ok"] and out["commit_sha"] is None
    rows = [json.loads(line) for line in (tmp_path / "ledger" / "prod-y.jsonl").read_text().splitlines()]
    assert any("github error" in r["result"] for r in rows)
