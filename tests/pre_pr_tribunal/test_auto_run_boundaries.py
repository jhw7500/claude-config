"""Independent drift and failure checks for explicitly granted automatic runs."""

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from pre_pr_tribunal import auto_run, cli, review_store, round_grant, verdict_store
from pre_pr_tribunal.gate import GateCode, evaluate_gate
from pre_pr_tribunal.model import Reviewer, SchemaError, TribunalError
from pre_pr_tribunal.review_context import reviewer_context_envelope
from pre_pr_tribunal.verdict_store import (
    begin_round,
    finalize_round,
    read_verdict,
    submit_reviewer_report,
)
from tests.pre_pr_tribunal.test_auto_run import _commit, _grant, _submit_round
from tests.pre_pr_tribunal.test_model_store import (
    NOW,
    execution,
    finding,
    honest_captures,
    report,
    write_json,
)


def _begin(repo, grant, *, runtime="codex", expected_head=None):
    return begin_round(
        repo, base="master", runtime=runtime, round_number=1,
        auto_run_id=grant["id"],
        expected_head=expected_head or grant["binding"]["snapshot"]["head_sha"],
        now=NOW,
    )


@pytest.mark.parametrize("runtime", ("claude", "codex"))
def test_changed_head_cannot_use_initial_auto_consent(git_repo, runtime):
    grant = _grant(git_repo, runtime)
    intended_head = _commit(git_repo, "foreign change before the first round")
    original_store = (git_repo / ".review/auto-runs.json").read_bytes()
    with pytest.raises(SchemaError, match="AUTO_RUN_BINDING_CHANGED"):
        _begin(git_repo, grant, runtime=runtime, expected_head=intended_head)
    assert not (git_repo / ".review/verdict.json").exists()
    assert (git_repo / ".review/auto-runs.json").read_bytes() == original_store


def test_different_runtime_cannot_use_auto_consent(git_repo):
    grant = _grant(git_repo, "codex")
    with pytest.raises(SchemaError):
        _begin(git_repo, grant, runtime="claude")
    assert not (git_repo / ".review/verdict.json").exists()


def test_renamed_branch_cannot_use_auto_consent(git_repo):
    grant = _grant(git_repo)
    subprocess.run(
        ["/usr/bin/git", "-C", str(git_repo), "branch", "-m", "different-writer"],
        check=True,
    )
    with pytest.raises(SchemaError, match="AUTO_RUN_BINDING_CHANGED"):
        _begin(git_repo, grant)
    assert not (git_repo / ".review/verdict.json").exists()


def test_changed_base_cannot_use_auto_consent(git_repo):
    grant = _grant(git_repo)
    # Move the remote-tracking base without editing the implementation HEAD.
    subprocess.run(
        ["/usr/bin/git", "-C", str(git_repo), "update-ref",
         "refs/remotes/origin/master", "HEAD"], check=True,
    )
    with pytest.raises(TribunalError):
        _begin(git_repo, grant)
    assert not (git_repo / ".review/verdict.json").exists()
    assert auto_run.status(git_repo)["rounds"] == []


def test_changed_contract_cannot_use_auto_consent(git_repo, monkeypatch):
    grant = _grant(git_repo)
    contract = auto_run.current_contract_binding()
    monkeypatch.setattr(
        auto_run, "current_contract_binding",
        lambda: replace(contract, report_text=contract.report_text + 1),
    )
    with pytest.raises(SchemaError, match="AUTO_RUN_BINDING_CHANGED"):
        _begin(git_repo, grant)
    assert not (git_repo / ".review/verdict.json").exists()


@pytest.mark.parametrize("unsafe", ("public_mode", "symlink", "invalid_json"))
def test_unsafe_auto_state_stops_before_publishing_a_round(git_repo, unsafe):
    grant = _grant(git_repo)
    store = git_repo / ".review/auto-runs.json"
    if unsafe == "public_mode":
        store.chmod(0o644)
    elif unsafe == "symlink":
        target = store.with_name("moved-auto-state.json")
        store.rename(target)
        store.symlink_to(target.name)
    else:
        store.write_text("{", encoding="utf-8")
    with pytest.raises(SchemaError, match="AUTO_RUN_(FILE_UNSAFE|INVALID)"):
        _begin(git_repo, grant)
    assert not (git_repo / ".review/verdict.json").exists()


@pytest.mark.parametrize("reason", ("CANCELLED", "PROVIDER_FAILURE", "INTEGRITY_ERROR"))
def test_controller_stop_preserves_consent_and_prevents_another_begin(git_repo, reason):
    grant = _grant(git_repo)
    stopped = auto_run.stop(git_repo, auto_run_id=grant["id"], reason=reason, now=NOW)
    assert stopped["stop_reason"] == reason
    assert stopped["binding"] == grant["binding"]
    assert stopped["rounds"] == []
    raw = (git_repo / ".review/auto-runs.json").read_bytes()
    with pytest.raises(SchemaError, match="AUTO_RUN_STOPPED"):
        _begin(git_repo, grant)
    assert (git_repo / ".review/auto-runs.json").read_bytes() == raw
    assert json.loads(raw)["runs"][0]["id"] == grant["id"]


COMMAND = "PATH=/usr/bin:/bin /usr/bin/gh pr create --base master"


def _replacement_grant(repo):
    preview = auto_run.preview(repo, base="master", runtime="codex", now=NOW)
    return auto_run.record_grant(
        repo, base="master", runtime="codex",
        expected_binding_sha256=preview["binding_sha256"], choice="100 자동",
        reason="replacement consent", channel="relayed", now=NOW,
        token_hex=lambda _size: "2" * 32,
    )


@pytest.mark.parametrize("completed_round", (False, True))
def test_cancelled_lineage_cannot_reset_round_budget(git_repo, completed_round):
    grant = _grant(git_repo)
    if completed_round:
        pending = _begin(git_repo, grant)
        _submit_round(git_repo, pending.snapshot, round_number=1, fail=True)
    auto_run.stop(git_repo, auto_run_id=grant["id"], reason="CANCELLED", now=NOW)
    _commit(git_repo, "fix after cancellation")
    path = git_repo / ".review/auto-runs.json"
    before = path.read_bytes()
    with pytest.raises(SchemaError, match="^AUTO_RUN_LINEAGE_RESTART_FORBIDDEN$"):
        _replacement_grant(git_repo)
    assert path.read_bytes() == before
    assert not (git_repo / ".review/auto-run-active.json").exists()


def test_integrity_stopped_pending_lineage_keeps_gate_and_evidence_closed(git_repo):
    grant = _grant(git_repo)
    _begin(git_repo, grant)
    verdict_path = git_repo / ".review/verdict.json"
    verdict_before = verdict_path.read_bytes()
    auto_run.stop(
        git_repo, auto_run_id=grant["id"], reason="INTEGRITY_ERROR", now=NOW,
    )
    _commit(git_repo, "fix after integrity stop")
    store_path = git_repo / ".review/auto-runs.json"
    store_before = store_path.read_bytes()

    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block
    with pytest.raises(SchemaError, match="^ROUND_TRANSITION_INVALID$"):
        begin_round(git_repo, base="master", runtime="codex", round_number=1, now=NOW)
    with pytest.raises(SchemaError, match="^AUTO_RUN_PENDING_VERDICT$"):
        _replacement_grant(git_repo)

    state = auto_run.status(git_repo, auto_run_id=grant["id"])
    assert state["status"] == "stopped"
    assert state["stop_reason"] == "INTEGRITY_ERROR"
    assert state["current"]["round"] == 1
    assert state["rounds"] == []
    assert verdict_path.read_bytes() == verdict_before
    assert store_path.read_bytes() == store_before
    assert not (git_repo / ".review/auto-run-active.json").exists()


def _integrity_stopped_with_fix(repo):
    grant = _grant(repo)
    _begin(repo, grant)
    auto_run.stop(repo, auto_run_id=grant["id"], reason="INTEGRITY_ERROR", now=NOW)
    head = _commit(repo, "fix after stopped integrity review")
    binding = auto_run.successor_preview(
        repo, predecessor_id=grant["id"], base="master", runtime="codex", now=NOW,
    )
    return grant, head, binding


def _successor(repo, predecessor, binding, *, hook=lambda _phase: None):
    return auto_run.record_successor_grant(
        repo, predecessor_id=predecessor["id"], base="master", runtime="codex",
        expected_binding_sha256=binding["binding_sha256"],
        choice="후속 심사 승인", reason="중단 계보의 독립 후속 심사 승인",
        channel="relayed", now=NOW, token_hex=lambda _size: "2" * 32,
        transition_hook=hook,
    )


def _synthetic_commit(repo, parent, changes, message, *, parents=None):
    index = repo / ".git" / f"synthetic-{hashlib.sha256(message.encode()).hexdigest()}.index"
    env = {**os.environ, "GIT_INDEX_FILE": os.fspath(index)}
    try:
        subprocess.run(
            ["/usr/bin/git", "-C", str(repo), "read-tree", parent],
            check=True, env=env,
        )
        for path, raw in changes.items():
            blob = subprocess.check_output(
                ["/usr/bin/git", "-C", str(repo), "hash-object", "-w", "--stdin"],
                input=raw, env=env,
            ).decode().strip()
            subprocess.run(
                [
                    "/usr/bin/git", "-C", str(repo), "update-index", "--add",
                    "--cacheinfo", f"100644,{blob},{path}",
                ],
                check=True, env=env,
            )
        tree = subprocess.check_output(
            ["/usr/bin/git", "-C", str(repo), "write-tree"], env=env,
        ).decode().strip()
        lineage = parents if parents is not None else (parent,)
        command = ["/usr/bin/git", "-C", str(repo), "commit-tree", tree]
        for ancestor in lineage:
            command.extend(("-p", ancestor))
        return subprocess.check_output(
            command, input=(message + "\n").encode(), env=env,
        ).decode().strip()
    finally:
        index.unlink(missing_ok=True)


def _integrity_stopped_with_main_fix(repo):
    old_base = subprocess.check_output(
        ["/usr/bin/git", "-C", str(repo), "rev-parse", "refs/remotes/origin/master"],
        text=True,
    ).strip()
    subprocess.run(
        [
            "/usr/bin/git", "-C", str(repo), "update-ref",
            "refs/remotes/origin/main", old_base,
        ],
        check=True,
    )
    preview = auto_run.preview(repo, base="main", runtime="codex", now=NOW)
    grant = auto_run.record_grant(
        repo, base="main", runtime="codex",
        expected_binding_sha256=preview["binding_sha256"], choice="100 자동",
        reason="main 후속 심사 기준선 승인", channel="relayed", now=NOW,
        token_hex=lambda _size: "1" * 32,
    )
    begin_round(
        repo, base="main", runtime="codex", round_number=1,
        auto_run_id=grant["id"],
        expected_head=grant["binding"]["snapshot"]["head_sha"], now=NOW,
    )
    auto_run.stop(repo, auto_run_id=grant["id"], reason="INTEGRITY_ERROR", now=NOW)
    return grant, _commit(repo, "fix after stopped integrity review")


def _advance_main_and_integrate(repo, predecessor, fix_head, *, variant=None, workflow_name="tribunal"):
    old_base = predecessor["binding"]["snapshot"]["base_sha"]
    config = (
        b"[policy]\n"
        b"\"**\" = \"iterative\"\n"
        b"\"tracked.txt\" = \"single\"\n"
        b"[reviewer.A]\n"
        b"enabled = true\n"
        b"model = { claude = \"inherit\", codex = \"inherit\" }\n"
        b"[reviewer.B]\n"
        b"enabled = true\n"
        b"model = { claude = \"inherit\", codex = \"inherit\" }\n"
        b"[reviewer.C]\n"
        b"enabled = true\n"
        b"model = { claude = \"inherit\", codex = \"inherit\" }\n"
    )
    if variant == "disable-reviewer":
        config = config.replace(b"[reviewer.C]\nenabled = true", b"[reviewer.C]\nenabled = false")
    new_base = _synthetic_commit(
        repo, old_base,
        {
            ".github/workflows/tribunal.yml": f"name: {workflow_name}\non: [push]\n".encode(),
            ".pre-pr-tribunal.toml": config,
        },
        "advance main",
    )
    subprocess.run(
        [
            "/usr/bin/git", "-C", str(repo), "update-ref",
            "refs/remotes/origin/main", new_base, old_base,
        ],
        check=True,
    )
    integrated = {
        "tracked.txt": subprocess.check_output(
            ["/usr/bin/git", "-C", str(repo), "show", f"{fix_head}:tracked.txt"],
        ),
    }
    parents = (fix_head, new_base)
    if variant == "parent-order":
        parents = (new_base, fix_head)
    elif variant == "one-parent":
        parents = (new_base,)
    elif variant == "changed-blob":
        integrated["tracked.txt"] = b"additional integration edit\n"
    elif variant == "extra-path":
        integrated["unexpected.txt"] = b"not part of either approved side\n"
    final_head = _synthetic_commit(
        repo, new_base, integrated, "integrate approved fix with current main",
        parents=parents,
    )
    subprocess.run(
        ["/usr/bin/git", "-C", str(repo), "switch", "-q", "-C", "feature", final_head],
        check=True,
    )
    return old_base, new_base, final_head


def _main_advance_successor(
    repo, predecessor, binding, *, choice="main 전진 후속 심사 승인", run_id="4" * 32,
    hook=lambda _phase: None,
):
    return auto_run.record_successor_grant(
        repo, predecessor_id=predecessor["id"], base="main", runtime="codex",
        expected_binding_sha256=binding["binding_sha256"],
        choice=choice,
        reason="현재 main을 반영한 독립 후속 심사 승인",
        channel="relayed", now=NOW, token_hex=lambda _size: run_id, transition_hook=hook,
    )


def _submit_main_advance_round(repo, pending, binding, *, finalize=True):
    expected = {
        "old_base_sha": binding["base_advance"]["old_base_sha"],
        "new_base_sha": binding["base_advance"]["new_base_sha"],
        "base_diff_sha256": binding["base_advance"]["base_diff_sha256"],
        "successor_binding_sha256": binding["binding_sha256"],
    }
    contexts = {
        reviewer: reviewer_context_envelope(pending, Reviewer(reviewer))
        for reviewer in "ABC"
    }
    assert all(context["base_advance"] == expected for context in contexts.values())

    normal = json.dumps(report(pending.snapshot, "A")).encode()
    with pytest.raises(SchemaError, match="^REPORT_SCHEMA_INVALID$"):
        submit_reviewer_report(
            repo, reviewer=Reviewer.A, raw=normal, now=NOW,
        )
    wrong = report(pending.snapshot, "A")
    wrong["snapshot"]["base_diff_sha256"] = "0" * 64
    with pytest.raises(SchemaError, match="^REPORT_SNAPSHOT_MISMATCH$"):
        submit_reviewer_report(
            repo, reviewer=Reviewer.A, raw=json.dumps(wrong).encode(), now=NOW,
        )
    for reviewer in "ABC":
        value = report(pending.snapshot, reviewer)
        value["snapshot"]["base_diff_sha256"] = expected["base_diff_sha256"]
        raw = json.dumps(value).encode()
        receipt = submit_reviewer_report(
            repo, reviewer=Reviewer(reviewer), raw=raw, now=NOW,
            captures=honest_captures(repo, raw) if reviewer == "B" else None,
        )
        assert receipt.context_sha256 == contexts[reviewer]["context_sha256"]
    return finalize_round(repo, now=NOW) if finalize else None


def test_same_main_base_successor_stays_offline_and_uses_normal_choice(
    git_repo, monkeypatch,
):
    predecessor, fix_head = _integrity_stopped_with_main_fix(git_repo)

    def unexpected_remote_lookup(*_args):
        raise AssertionError("same-base successor must not query authoritative main")

    monkeypatch.setattr(
        auto_run, "_remote_main_oid", unexpected_remote_lookup, raising=False,
    )
    binding = auto_run.successor_preview(
        git_repo, predecessor_id=predecessor["id"], base="main",
        runtime="codex", now=NOW,
    )
    assert "base_advance" not in binding
    successor = auto_run.record_successor_grant(
        git_repo, predecessor_id=predecessor["id"], base="main", runtime="codex",
        expected_binding_sha256=binding["binding_sha256"],
        choice="후속 심사 승인", reason="동일 base 독립 후속 심사 승인",
        channel="relayed", now=NOW, token_hex=lambda _size: "4" * 32,
    )
    pending = begin_round(
        git_repo, base="main", runtime="codex", round_number=1,
        auto_run_id=successor["id"], expected_head=fix_head, now=NOW,
    )
    assert _submit_round(
        git_repo, pending.snapshot, round_number=1, fail=False,
    ).gate.status.value == "pass"


def test_main_advance_successor_binds_exact_integration_and_fresh_finalization(
    git_repo, monkeypatch,
):
    predecessor, fix_head = _integrity_stopped_with_main_fix(git_repo)
    predecessor_store = (git_repo / ".review/auto-runs.json").read_bytes()
    predecessor_verdict = (git_repo / ".review/verdict.json").read_bytes()
    old_base, new_base, final_head = _advance_main_and_integrate(
        git_repo, predecessor, fix_head,
    )
    monkeypatch.setattr(
        auto_run, "_remote_main_oid", lambda *_args: new_base, raising=False,
    )

    binding = auto_run.successor_preview(
        git_repo, predecessor_id=predecessor["id"], base="main",
        runtime="codex", now=NOW,
    )
    assert {
        key: binding["base_advance"][key]
        for key in (
            "old_base_sha", "new_base_sha", "fix_head_sha", "changed_paths",
            "workflow_paths", "prior_policy",
        )
    } == {
        "old_base_sha": old_base,
        "new_base_sha": new_base,
        "fix_head_sha": fix_head,
        "changed_paths": [
            ".github/workflows/tribunal.yml", ".pre-pr-tribunal.toml",
        ],
        "workflow_paths": [".github/workflows/tribunal.yml"],
        "prior_policy": predecessor["binding"]["policy"],
    }
    assert binding["snapshot"]["base_sha"] == new_base
    assert binding["snapshot"]["head_sha"] == final_head
    assert binding["snapshot"]["merge_base_sha"] == new_base
    assert binding["snapshot"]["initial_paths"] == ["tracked.txt"]
    assert binding["policy"] != binding["base_advance"]["prior_policy"]
    assert binding["max_rounds"] == 2
    base_diff = subprocess.check_output([
        "/usr/bin/git", "-C", str(git_repo), "diff", "--binary",
        "--no-ext-diff", "--no-textconv", "--full-index", f"{old_base}..{new_base}",
    ])
    assert hashlib.sha256(base_diff).hexdigest() == binding["base_advance"][
        "base_diff_sha256"
    ]
    assert subprocess.check_output(
        [
            "/usr/bin/git", "-C", str(git_repo), "rev-list",
            "--parents", "-n", "1", final_head,
        ],
        text=True,
    ).split() == [final_head, fix_head, new_base]

    before = _review_layout(git_repo)
    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_CONSENT_REQUIRED$"):
        _main_advance_successor(
            git_repo, predecessor, binding, choice="후속 심사 승인",
        )
    assert _review_layout(git_repo) == before

    successor = _main_advance_successor(git_repo, predecessor, binding)
    assert successor["binding"] == binding
    assert successor["max_rounds"] == 2
    canonical = git_repo / ".review/auto-run-predecessors" / predecessor["id"]
    assert (canonical / "auto-runs.json").read_bytes() == predecessor_store
    assert (canonical / "canonical/verdict.json").read_bytes() == predecessor_verdict

    pending = begin_round(
        git_repo, base="main", runtime="codex", round_number=1,
        auto_run_id=successor["id"], expected_head=final_head, now=NOW,
    )
    assert pending.base_sha == new_base
    assert pending.head_sha == final_head
    assert _submit_main_advance_round(
        git_repo, pending, binding,
    ).gate.status.value == "pass"
    assert (canonical / "auto-runs.json").read_bytes() == predecessor_store
    assert (canonical / "canonical/verdict.json").read_bytes() == predecessor_verdict


@pytest.mark.parametrize("next_base", ["same", "advanced", "remote-only"])
def test_interrupted_main_advance_keeps_pending_review_scope(git_repo, monkeypatch, next_base):
    original, first_fix = _integrity_stopped_with_main_fix(git_repo)
    _, main, integrated = _advance_main_and_integrate(git_repo, original, first_fix)
    remote = [main]
    monkeypatch.setattr(auto_run, "_remote_main_oid", lambda _: remote[0])
    args = dict(base="main", runtime="codex", now=NOW)
    initial = auto_run.successor_preview(git_repo, predecessor_id=original["id"], **args)
    first = _main_advance_successor(git_repo, original, initial)
    begin_round(git_repo, round_number=1, auto_run_id=first["id"], expected_head=integrated, **args)
    auto_run.stop(git_repo, auto_run_id=first["id"], reason="INTEGRITY_ERROR", now=NOW)
    fix = _commit(git_repo, "follow-up scoped fix")
    if next_base == "advanced":
        _, remote[0], _ = _advance_main_and_integrate(git_repo, first, fix, workflow_name="next")
    elif next_base == "remote-only":
        remote[0] = _synthetic_commit(git_repo, main, {"notes.txt": b"next main"}, "next main")

    before = _review_layout(git_repo)
    if next_base != "same":
        error = ("AUTO_RUN_SUCCESSOR_BASE_ADVANCE_PENDING" if next_base == "advanced"
                 else "AUTO_RUN_SUCCESSOR_BASE_UNVERIFIED")
        with pytest.raises(SchemaError, match=f"^{error}$"):
            auto_run.successor_preview(git_repo, predecessor_id=first["id"], **args)
        assert _review_layout(git_repo) == before
        return

    binding = auto_run.successor_preview(git_repo, predecessor_id=first["id"], **args)
    assert _review_layout(git_repo) == before
    assert binding["base_advance"] == initial["base_advance"]
    assert binding["snapshot"]["head_sha"] == fix
    assert binding["binding_sha256"] != initial["binding_sha256"]
    assert binding["predecessor"]["consumed_rounds"] == 2
    assert binding["max_rounds"] == 1
    def interrupt(phase):
        if phase == "stage-manifest":
            raise RuntimeError("interrupted grant")

    with pytest.raises(RuntimeError, match="interrupted grant"):
        _main_advance_successor(git_repo, first, binding, run_id="5" * 32, hook=interrupt)
    last = _main_advance_successor(git_repo, first, binding, run_id="5" * 32)
    after = _review_layout(git_repo)
    assert auto_run.successor_preview(git_repo, predecessor_id=first["id"], **args) == binding
    assert _main_advance_successor(git_repo, first, binding, run_id="5" * 32) == last
    assert _review_layout(git_repo) == after
    archived = git_repo / ".review/auto-run-predecessors" / first["id"]
    assert (archived / "auto-runs.json").read_bytes() == before["auto-runs.json"][2]
    assert (archived / "canonical/verdict.json").read_bytes() == before["verdict.json"][2]
    pending = begin_round(git_repo, round_number=1, auto_run_id=last["id"], expected_head=fix, **args)
    assert _submit_main_advance_round(git_repo, pending, binding).gate.status.value == "pass"


def test_main_advance_successor_begin_rejects_authoritative_drift_after_grant(
    git_repo, monkeypatch,
):
    predecessor, fix_head = _integrity_stopped_with_main_fix(git_repo)
    _old_base, new_base, final_head = _advance_main_and_integrate(
        git_repo, predecessor, fix_head,
    )
    authoritative = [new_base]
    monkeypatch.setattr(
        auto_run, "_remote_main_oid", lambda *_args: authoritative[0], raising=False,
    )
    binding = auto_run.successor_preview(
        git_repo, predecessor_id=predecessor["id"], base="main",
        runtime="codex", now=NOW,
    )
    successor = _main_advance_successor(git_repo, predecessor, binding)
    authoritative[0] = _synthetic_commit(
        git_repo, new_base,
        {".github/workflows/later.yml": b"name: later\non: [push]\n"},
        "advance authoritative main before successor begin",
    )

    with pytest.raises(
        SchemaError,
        match="^AUTO_RUN_SUCCESSOR_(BASE_UNVERIFIED|STALE|BINDING_CHANGED)$",
    ):
        begin_round(
            git_repo, base="main", runtime="codex", round_number=1,
            auto_run_id=successor["id"], expected_head=final_head, now=NOW,
        )
    assert not (git_repo / ".review/verdict.json").exists()
    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block


def test_main_advance_first_finalize_rejects_authoritative_drift(
    git_repo, monkeypatch,
):
    predecessor, fix_head = _integrity_stopped_with_main_fix(git_repo)
    _old_base, new_base, final_head = _advance_main_and_integrate(
        git_repo, predecessor, fix_head,
    )
    authoritative = [new_base]
    monkeypatch.setattr(
        auto_run, "_remote_main_oid", lambda *_args: authoritative[0], raising=False,
    )
    binding = auto_run.successor_preview(
        git_repo, predecessor_id=predecessor["id"], base="main",
        runtime="codex", now=NOW,
    )
    successor = _main_advance_successor(git_repo, predecessor, binding)
    pending = begin_round(
        git_repo, base="main", runtime="codex", round_number=1,
        auto_run_id=successor["id"], expected_head=final_head, now=NOW,
    )
    _submit_main_advance_round(git_repo, pending, binding, finalize=False)
    authoritative[0] = _synthetic_commit(
        git_repo, new_base,
        {".github/workflows/later.yml": b"name: later\non: [push]\n"},
        "advance authoritative main before first finalize",
    )

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_BASE_UNVERIFIED$"):
        finalize_round(git_repo, now=NOW)
    assert read_verdict(git_repo).gate.status.value == "in_progress"
    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block


def test_main_advance_finalize_retry_uses_completed_ledger_after_live_drift(
    git_repo, monkeypatch,
):
    predecessor, fix_head = _integrity_stopped_with_main_fix(git_repo)
    _old_base, new_base, final_head = _advance_main_and_integrate(
        git_repo, predecessor, fix_head,
    )
    authoritative = [new_base]
    monkeypatch.setattr(
        auto_run, "_remote_main_oid", lambda *_args: authoritative[0], raising=False,
    )
    binding = auto_run.successor_preview(
        git_repo, predecessor_id=predecessor["id"], base="main",
        runtime="codex", now=NOW,
    )
    successor = _main_advance_successor(git_repo, predecessor, binding)
    pending = begin_round(
        git_repo, base="main", runtime="codex", round_number=1,
        auto_run_id=successor["id"], expected_head=final_head, now=NOW,
    )

    def interrupt_publication(*_args, **_kwargs):
        raise SchemaError("INJECTED_WRITE_FAILURE")

    with monkeypatch.context() as patch:
        patch.setattr(auto_run, "_remove_active_locked", interrupt_publication)
        with pytest.raises(SchemaError, match="^INJECTED_WRITE_FAILURE$"):
            _submit_main_advance_round(git_repo, pending, binding)
    recorded = auto_run.status(git_repo, auto_run_id=successor["id"])
    assert recorded["rounds"][0]["head_sha"] == final_head
    authoritative[0] = _synthetic_commit(
        git_repo, new_base,
        {".github/workflows/later.yml": b"name: later\non: [push]\n"},
        "advance authoritative main after completed ledger",
    )

    final = finalize_round(git_repo, now=NOW)
    assert final.gate.status.value == "pass"
    assert auto_run.status(git_repo, auto_run_id=successor["id"])["stop_reason"] == "PASS"
    command = "PATH=/usr/bin:/bin /usr/bin/gh pr create --base main"
    decision = evaluate_gate(git_repo, command, runtime="codex")
    assert decision.block
    assert decision.code is GateCode.VERDICT_STALE
    authoritative[0] = new_base
    assert evaluate_gate(git_repo, command, runtime="codex").code is GateCode.PASS


def test_main_advance_successor_grant_rejects_authoritative_approval_drift(
    git_repo, monkeypatch,
):
    predecessor, fix_head = _integrity_stopped_with_main_fix(git_repo)
    _old_base, new_base, _final_head = _advance_main_and_integrate(
        git_repo, predecessor, fix_head,
    )
    authoritative = [new_base]
    monkeypatch.setattr(
        auto_run, "_remote_main_oid", lambda *_args: authoritative[0], raising=False,
    )
    binding = auto_run.successor_preview(
        git_repo, predecessor_id=predecessor["id"], base="main",
        runtime="codex", now=NOW,
    )
    authoritative[0] = _synthetic_commit(
        git_repo, new_base,
        {".github/workflows/later.yml": b"name: later\non: [push]\n"},
        "advance authoritative main after approval preview",
    )
    before = _review_layout(git_repo)

    with pytest.raises(
        SchemaError,
        match="^AUTO_RUN_SUCCESSOR_(BASE_UNVERIFIED|STALE|BINDING_CHANGED)$",
    ):
        _main_advance_successor(git_repo, predecessor, binding)
    assert _review_layout(git_repo) == before


def test_main_advance_successor_rejects_non_fast_forward_base(
    git_repo, monkeypatch,
):
    predecessor, fix_head = _integrity_stopped_with_main_fix(git_repo)
    old_base = predecessor["binding"]["snapshot"]["base_sha"]
    unrelated = _synthetic_commit(
        git_repo, old_base, {"unrelated.txt": b"unrelated root\n"},
        "unrelated replacement base", parents=(),
    )
    subprocess.run(
        [
            "/usr/bin/git", "-C", str(git_repo), "update-ref",
            "refs/remotes/origin/main", unrelated, old_base,
        ],
        check=True,
    )
    final_head = _synthetic_commit(
        git_repo, unrelated,
        {"tracked.txt": subprocess.check_output([
            "/usr/bin/git", "-C", str(git_repo), "show", f"{fix_head}:tracked.txt",
        ])},
        "merge fix with unrelated base", parents=(fix_head, unrelated),
    )
    subprocess.run(
        ["/usr/bin/git", "-C", str(git_repo), "switch", "-q", "-C", "feature", final_head],
        check=True,
    )
    monkeypatch.setattr(
        auto_run, "_remote_main_oid", lambda *_args: unrelated, raising=False,
    )
    before = _review_layout(git_repo)

    with pytest.raises(SchemaError):
        auto_run.successor_preview(
            git_repo, predecessor_id=predecessor["id"], base="main",
            runtime="codex", now=NOW,
        )
    assert _review_layout(git_repo) == before


@pytest.mark.parametrize(("variant", "error"), (
    ("extra-path", "AUTO_RUN_SUCCESSOR_BINDING_CHANGED"),
    ("changed-blob", "AUTO_RUN_SUCCESSOR_INTEGRATION_UNVERIFIED"),
    ("one-parent", "AUTO_RUN_SUCCESSOR_INTEGRATION_UNVERIFIED"),
    ("parent-order", "AUTO_RUN_SUCCESSOR_INTEGRATION_UNVERIFIED"),
    ("disable-reviewer", "AUTO_RUN_SUCCESSOR_POLICY_CHANGED"),
))
def test_main_advance_successor_rejects_unapproved_integration_content(
    git_repo, monkeypatch, variant, error,
):
    predecessor, fix_head = _integrity_stopped_with_main_fix(git_repo)
    _old_base, new_base, _final_head = _advance_main_and_integrate(
        git_repo, predecessor, fix_head, variant=variant,
    )
    monkeypatch.setattr(
        auto_run, "_remote_main_oid", lambda *_args: new_base, raising=False,
    )
    before = _review_layout(git_repo)

    with pytest.raises(SchemaError, match=f"^(AUTO_RUN_SUCCESSOR_BINDING_CHANGED|{error})$"):
        auto_run.successor_preview(
            git_repo, predecessor_id=predecessor["id"], base="main",
            runtime="codex", now=NOW,
        )
    assert _review_layout(git_repo) == before


def _seed_stopped_runs(repo, predecessor, total):
    store_path = repo / ".review/auto-runs.json"
    store = json.loads(store_path.read_bytes())
    current = auto_run.status(repo, auto_run_id=predecessor["id"])
    template = {**current, "current": None, "rounds": [], "stop_reason": "CANCELLED"}
    store["runs"] = [
        {**template, "id": f"{number:032x}"}
        for number in range(3, total + 2)
    ] + [current]
    raw = json.dumps(store, ensure_ascii=False, separators=(",", ":")).encode()
    assert len(store["runs"]) == total
    assert len(raw) <= auto_run.MAX_STORE_BYTES
    store_path.write_bytes(raw)
    store_path.chmod(0o600)


def _review_layout(repo):
    root = repo / ".review"
    return {
        path.relative_to(root).as_posix(): (
            "directory" if path.is_dir() else "file",
            path.stat().st_mode & 0o777,
            None if path.is_dir() else path.read_bytes(),
        )
        for path in sorted(root.rglob("*"))
    }


def test_successor_archives_pending_evidence_and_requires_fresh_pass(git_repo):
    predecessor, head, binding = _integrity_stopped_with_fix(git_repo)
    successor = _successor(git_repo, predecessor, binding)

    assert successor["max_rounds"] == 2
    archive = git_repo / ".review/auto-run-predecessors" / predecessor["id"]
    assert (archive / "canonical/verdict.json").is_file()
    assert not (git_repo / ".review/verdict.json").exists()
    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block

    pending = begin_round(
        git_repo, base="master", runtime="codex", round_number=1,
        auto_run_id=successor["id"], expected_head=head, now=NOW,
    )
    final = _submit_round(git_repo, pending.snapshot, round_number=1, fail=False)
    assert final.gate.status.value == "pass"
    assert auto_run.status(git_repo, auto_run_id=successor["id"])["stop_reason"] == "PASS"
    assert not evaluate_gate(git_repo, COMMAND, runtime="codex").block


@pytest.mark.parametrize("capacity", ("run-count", "serialized-size"))
def test_successor_capacity_rejection_precedes_all_persistent_changes(
    git_repo, monkeypatch, capacity,
):
    predecessor, _head, _binding = _integrity_stopped_with_fix(git_repo)
    if capacity == "run-count":
        _seed_stopped_runs(git_repo, predecessor, 64)
        error = "AUTO_RUN_STORE_FULL"
    else:
        error = "AUTO_RUN_TOO_LARGE"
    binding = auto_run.successor_preview(
        git_repo, predecessor_id=predecessor["id"], base="master",
        runtime="codex", now=NOW,
    )
    if capacity == "serialized-size":
        store_size = (git_repo / ".review/auto-runs.json").stat().st_size
        monkeypatch.setattr(auto_run, "MAX_STORE_BYTES", store_size + 1)
    before = _review_layout(git_repo)
    phases = []
    with pytest.raises(SchemaError, match=f"^{error}$"):
        _successor(git_repo, predecessor, binding, hook=phases.append)

    assert phases == []
    assert _review_layout(git_repo) == before
    state = auto_run.stop(
        git_repo, auto_run_id=predecessor["id"], reason="INTEGRITY_ERROR", now=NOW,
    )
    assert state["current"]["round"] == 1
    assert _review_layout(git_repo) == before


def test_successor_manifest_byte_limit_precedes_publication(git_repo, monkeypatch):
    predecessor, _head, binding = _integrity_stopped_with_fix(git_repo)
    before = _review_layout(git_repo)
    manifest_raw = b""

    def measure(_review_fd, _predecessor_id, *, manifest, **_kwargs):
        nonlocal manifest_raw
        manifest_raw = auto_run._canonical(manifest)
        raise InterruptedError("measure before publication")

    with monkeypatch.context() as probe:
        probe.setattr(auto_run, "_publish_successor_manifest", measure)
        with pytest.raises(InterruptedError, match="measure before publication"):
            _successor(git_repo, predecessor, binding)
    assert 0 < len(manifest_raw) <= 256 * 1024
    assert _review_layout(git_repo) == before

    open_directory = auto_run.open_directory

    def reject_archive_creation(directory, name, **kwargs):
        if name == auto_run._SUCCESSOR_ARCHIVE and kwargs.get("create"):
            pytest.fail("publication started before capacity rejection")
        return open_directory(directory, name, **kwargs)

    with monkeypatch.context() as limited:
        limited.setattr(auto_run, "MAX_SUCCESSOR_MANIFEST_BYTES", len(manifest_raw) - 1, raising=False)
        limited.setattr(auto_run, "open_directory", reject_archive_creation)
        for _ in range(2):
            with pytest.raises(SchemaError, match="^AUTO_RUN_ARCHIVE_UNSAFE$"):
                _successor(git_repo, predecessor, binding)
            assert _review_layout(git_repo) == before

    monkeypatch.setattr(auto_run, "MAX_SUCCESSOR_MANIFEST_BYTES", len(manifest_raw))
    successor = _successor(git_repo, predecessor, binding)
    archive = git_repo / ".review/auto-run-predecessors" / predecessor["id"]
    assert (archive / "manifest.json").read_bytes() == manifest_raw
    after = _review_layout(git_repo)
    assert _successor(git_repo, predecessor, binding) == successor
    assert _review_layout(git_repo) == after


def test_successor_at_sixty_three_runs_reuses_stored_transition(git_repo):
    predecessor, _head, _binding = _integrity_stopped_with_fix(git_repo)
    _seed_stopped_runs(git_repo, predecessor, 63)
    binding = auto_run.successor_preview(
        git_repo, predecessor_id=predecessor["id"], base="master",
        runtime="codex", now=NOW,
    )

    def interrupt(phase):
        if phase == "stored":
            raise RuntimeError("simulated interruption")

    with pytest.raises(RuntimeError, match="simulated interruption"):
        _successor(git_repo, predecessor, binding, hook=interrupt)
    store_after_interruption = (git_repo / ".review/auto-runs.json").read_bytes()
    recorded = auto_run.status(git_repo)
    layout_after_interruption = _review_layout(git_repo)

    restored = _successor(git_repo, predecessor, binding)
    store = json.loads((git_repo / ".review/auto-runs.json").read_bytes())
    assert len(store["runs"]) == 64
    assert [run["id"] for run in store["runs"]].count(restored["id"]) == 1
    assert restored == recorded
    assert (git_repo / ".review/auto-runs.json").read_bytes() == store_after_interruption
    final_layout = _review_layout(git_repo)
    added = final_layout.keys() - layout_after_interruption.keys()
    assert added == {"auto-run-active.json"}
    active = final_layout["auto-run-active.json"]
    assert active[:2] == ("file", 0o600)
    assert json.loads(active[2])["id"] == restored["id"]
    assert {name: final_layout[name] for name in layout_after_interruption} == layout_after_interruption
    assert _successor(git_repo, predecessor, binding) == restored
    assert _review_layout(git_repo) == final_layout


@pytest.mark.parametrize("phase", (
    "stage-created", "stage-store", "stage-manifest", "prepared", "entry",
    "archived", "stored", "activated",
))
def test_successor_interruption_retries_without_duplicate_or_manual_bypass(git_repo, phase):
    predecessor, _head, binding = _integrity_stopped_with_fix(git_repo)

    def interrupt(current):
        if current == phase:
            raise RuntimeError("simulated interruption")

    with pytest.raises(RuntimeError, match="simulated interruption"):
        _successor(git_repo, predecessor, binding, hook=interrupt)
    if phase != "activated":
        with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_PENDING$"):
            begin_round(git_repo, base="master", runtime="codex", round_number=1, now=NOW)
        with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_PENDING$"):
            auto_run.preview(git_repo, base="master", runtime="codex", now=NOW)

    restored = _successor(git_repo, predecessor, binding)
    store = json.loads((git_repo / ".review/auto-runs.json").read_bytes())
    assert [run["id"] for run in store["runs"]].count(restored["id"]) == 1
    assert json.loads((git_repo / ".review/auto-run-active.json").read_bytes())["id"] == restored["id"]


def test_stop_waits_for_successor_activation(git_repo):
    predecessor, _head, binding = _integrity_stopped_with_fix(git_repo)

    def interrupt(phase):
        if phase == "stored":
            raise RuntimeError("simulated interruption")

    with pytest.raises(RuntimeError, match="simulated interruption"):
        _successor(git_repo, predecessor, binding, hook=interrupt)

    store = git_repo / ".review/auto-runs.json"
    before = store.read_bytes()
    recorded = auto_run.status(git_repo)
    for run_id in (predecessor["id"], recorded["id"]):
        with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_PENDING$"):
            auto_run.stop(git_repo, auto_run_id=run_id, reason="USER_STOPPED", now=NOW)
        assert store.read_bytes() == before

    successor = _successor(git_repo, predecessor, binding)
    stopped = auto_run.stop(git_repo, auto_run_id=successor["id"], reason="USER_STOPPED", now=NOW)
    assert successor == recorded
    assert stopped["stop_reason"] == "USER_STOPPED"
    assert auto_run.status(git_repo, auto_run_id=successor["id"]) == stopped
    assert auto_run.stop(git_repo, auto_run_id=successor["id"], reason="USER_STOPPED", now=NOW) == stopped


def test_successor_resume_rejects_staged_manifest_changed_after_approval(git_repo):
    predecessor, _head, binding = _integrity_stopped_with_fix(git_repo)

    def interrupt(phase):
        if phase == "stage-manifest":
            raise RuntimeError("simulated interruption")

    with pytest.raises(RuntimeError, match="simulated interruption"):
        _successor(git_repo, predecessor, binding, hook=interrupt)
    staged = (
        git_repo / ".review/auto-run-predecessors"
        / f".{predecessor['id']}.staging/manifest.json"
    )
    manifest = json.loads(staged.read_bytes())
    manifest["entries"][0]["record"]["mode"] = 0o600
    staged.write_text(
        json.dumps(manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
        encoding="utf-8",
    )
    staged.chmod(0o600)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED$"):
        _successor(git_repo, predecessor, binding)
    assert not (git_repo / ".review/auto-run-active.json").exists()


def test_successor_begin_rejects_changed_predecessor_canonical(git_repo):
    predecessor, head, binding = _integrity_stopped_with_fix(git_repo)
    successor = _successor(git_repo, predecessor, binding)
    archived = (
        git_repo / ".review/auto-run-predecessors" / predecessor["id"]
        / "canonical/verdict.json"
    )
    archived.write_bytes(archived.read_bytes() + b"\n")

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED$"):
        begin_round(
            git_repo, base="master", runtime="codex", round_number=1,
            auto_run_id=successor["id"], expected_head=head, now=NOW,
        )
    assert not (git_repo / ".review/verdict.json").exists()


def test_successor_begin_rejects_canonical_and_manifest_changed_together(git_repo):
    predecessor, head, binding = _integrity_stopped_with_fix(git_repo)
    successor = _successor(git_repo, predecessor, binding)
    root = git_repo / ".review/auto-run-predecessors" / predecessor["id"]
    archived = root / "canonical/verdict.json"
    archived.write_bytes(archived.read_bytes() + b"\n")
    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    entry = next(
        item for item in manifest["entries"]
        if bytes.fromhex(item["name"]) == b"verdict.json"
    )
    entry["record"]["size"] = archived.stat().st_size
    entry["record"]["sha256"] = hashlib.sha256(archived.read_bytes()).hexdigest()
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
        encoding="utf-8",
    )
    manifest_path.chmod(0o600)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED$"):
        begin_round(
            git_repo, base="master", runtime="codex", round_number=1,
            auto_run_id=successor["id"], expected_head=head, now=NOW,
        )
    assert not (git_repo / ".review/verdict.json").exists()


def test_successor_common_validator_recomputes_binding_payload(git_repo):
    predecessor, head, binding = _integrity_stopped_with_fix(git_repo)
    successor = _successor(git_repo, predecessor, binding)
    manifest_path = (
        git_repo / ".review/auto-run-predecessors" / predecessor["id"]
        / "manifest.json"
    )
    manifest = json.loads(manifest_path.read_bytes())
    manifest["successor"]["binding"]["max_rounds"] = 1
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
        encoding="utf-8",
    )
    manifest_path.chmod(0o600)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED$"):
        auto_run.successor_preview(
            git_repo, predecessor_id=predecessor["id"], base="master",
            runtime="codex", now=NOW,
        )
    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED$"):
        begin_round(
            git_repo, base="master", runtime="codex", round_number=1,
            auto_run_id=successor["id"], expected_head=head, now=NOW,
        )


def test_successor_finalize_keeps_pending_when_predecessor_changes(git_repo):
    predecessor, head, binding = _integrity_stopped_with_fix(git_repo)
    successor = _successor(git_repo, predecessor, binding)
    pending = begin_round(
        git_repo, base="master", runtime="codex", round_number=1,
        auto_run_id=successor["id"], expected_head=head, now=NOW,
    )
    archived = (
        git_repo / ".review/auto-run-predecessors" / predecessor["id"]
        / "canonical/verdict.json"
    )
    archived.write_bytes(archived.read_bytes() + b"\n")

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED$"):
        _submit_round(git_repo, pending.snapshot, round_number=1, fail=False)
    assert read_verdict(git_repo).gate.status.value == "in_progress"
    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block


def test_successor_preview_binds_all_canonical_evidence(git_repo):
    predecessor, _head, binding = _integrity_stopped_with_fix(git_repo)
    attempt = git_repo / ".review/attempts"
    attempt.mkdir(mode=0o700)
    (attempt / "late.json").write_text("{}", encoding="utf-8")
    (attempt / "late.json").chmod(0o600)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_BINDING_CHANGED$"):
        _successor(git_repo, predecessor, binding)
    assert not (git_repo / ".review/auto-run-predecessors").exists()


def test_successor_round_budget_is_inherited_across_lineage(git_repo):
    predecessor, head, binding = _integrity_stopped_with_fix(git_repo)
    first = _successor(git_repo, predecessor, binding)
    begin_round(
        git_repo, base="master", runtime="codex", round_number=1,
        auto_run_id=first["id"], expected_head=head, now=NOW,
    )
    auto_run.stop(git_repo, auto_run_id=first["id"], reason="INTEGRITY_ERROR", now=NOW)
    _commit(git_repo, "second fix after stopped successor")
    second_binding = auto_run.successor_preview(
        git_repo, predecessor_id=first["id"], base="master", runtime="codex", now=NOW,
    )
    second = auto_run.record_successor_grant(
        git_repo, predecessor_id=first["id"], base="master", runtime="codex",
        expected_binding_sha256=second_binding["binding_sha256"],
        choice="후속 심사 승인", reason="마지막 독립 후속 심사 승인", channel="relayed",
        now=NOW, token_hex=lambda _size: "3" * 32,
    )
    assert second["max_rounds"] == 1


def test_successor_accepts_authenticated_ancestor_round_archive_additions(git_repo):
    predecessor = _grant(git_repo)
    first = _begin(git_repo, predecessor)
    _submit_round(git_repo, first.snapshot, round_number=1, fail=True)
    fix = _commit(git_repo, "first bounded fix")
    decisions = write_json(
        git_repo / ".review/inbox/round-1/decisions.json",
        [{
            "id": "D-R1-A-001",
            "finding_ref": {"round": 1, "id": "A-R1-001", "reviewer": "A"},
            "disposition": "fixed",
            "rationale": "Covered by a focused regression.",
            "executions": [execution("D-R1-E001")],
        }],
    )
    second = begin_round(
        git_repo, base="master", runtime="codex", round_number=2,
        decisions_path=decisions, auto_run_id=predecessor["id"],
        expected_head=fix, fix_commits=(fix,), now=NOW,
    )
    auto_run.stop(
        git_repo, auto_run_id=predecessor["id"], reason="INTEGRITY_ERROR", now=NOW,
    )
    successor_head = _commit(git_repo, "second bounded fix")
    binding = auto_run.successor_preview(
        git_repo, predecessor_id=predecessor["id"], base="master",
        runtime="codex", now=NOW,
    )
    successor = _successor(git_repo, predecessor, binding)
    assert successor["max_rounds"] == 1
    assert (git_repo / f".review/auto-run-archive/{predecessor['id']}/round-1/verdict.json").is_file()
    pending = begin_round(
        git_repo, base="master", runtime="codex", round_number=1,
        auto_run_id=successor["id"], expected_head=successor_head, now=NOW,
    )
    assert pending.head_sha == successor_head
    assert _submit_round(git_repo, pending.snapshot, round_number=1, fail=False).gate.status.value == "pass"


_SAME_HEAD_CHOICE = "같은 커밋 후속 심사 승인"


def _stop_for_integrity(repo, grant):
    auto_run.stop(repo, auto_run_id=grant["id"], reason="INTEGRITY_ERROR", now=NOW)


def _same_head_preview(repo, predecessor, *, base="master"):
    return auto_run.successor_preview(
        repo, predecessor_id=predecessor["id"], base=base, runtime="codex", now=NOW,
    )


def _same_head_successor(
    repo, predecessor, binding, *, base="master", choice=_SAME_HEAD_CHOICE, run_id="5" * 32,
    hook=lambda _phase: None,
):
    return auto_run.record_successor_grant(
        repo, predecessor_id=predecessor["id"], base=base, runtime="codex",
        expected_binding_sha256=binding["binding_sha256"], choice=choice,
        reason="도구 문제로 멈춘 심사를 같은 커밋에서 재개", channel="relayed", now=NOW,
        token_hex=lambda _size: run_id, transition_hook=hook,
    )


def _report_bytes(pending, reviewer, *severities, **fields):
    number = pending.round
    prior = ()
    if number > 1 and reviewer == "A":
        prior = ({
            "decision_id": f"D-R{number - 1}-A-001",
            "outcome": "accepted",
            "replacement_finding_id": None,
        },)
    return json.dumps(report(
        pending.snapshot, reviewer, round_number=number,
        prior_decisions=fields.pop("prior_decisions", prior),
        findings=[
            finding(
                f"{reviewer}-R{number}-{index:03d}", reviewer=reviewer, severity=severity,
                execution_ids=(f"B-R{number}-E999",) if reviewer == "B" else (),
            )
            for index, severity in enumerate(severities, 1)
        ],
        **fields,
    )).encode()


def _seal(repo, pending, reviewer, *severities, **fields):
    raw = _report_bytes(pending, reviewer, *severities, **fields)
    submit_reviewer_report(
        repo, reviewer=Reviewer(reviewer), raw=raw, now=NOW,
        captures=honest_captures(repo, raw) if reviewer == "B" else None,
    )
    return raw


def _begin_pending_round(repo, run, round_number):
    """Return round 1 of the run, or round 2 on a fix commit after a failed round 1."""
    pending = _begin(repo, run)
    if round_number == 1:
        return pending
    _submit_round(repo, pending.snapshot, round_number=1, fail=True)
    fix = _commit(repo, "fix after round 1")
    decisions = write_json(
        repo / ".review/inbox/round-1/decisions.json",
        [{
            "id": "D-R1-A-001",
            "finding_ref": {"round": 1, "id": "A-R1-001", "reviewer": "A"},
            "disposition": "fixed",
            "rationale": "Covered by a new regression test.",
            "executions": [execution("D-R1-E001")],
        }],
    )
    return begin_round(
        repo, base="master", runtime="codex", round_number=2,
        decisions_path=decisions, auto_run_id=run["id"],
        expected_head=fix, fix_commits=(fix,), now=NOW,
    )


def test_same_head_successor_preview_discloses_what_the_restart_sets_aside(git_repo):
    predecessor = _grant(git_repo)
    pending = _begin(git_repo, predecessor)
    _seal(git_repo, pending, "A", "MEDIUM")
    verdict_store.record_reviewer_failure(
        git_repo, reviewer=Reviewer.B, reason_code="REVIEWER_FAILED",
    )
    _stop_for_integrity(git_repo, predecessor)

    binding = _same_head_preview(git_repo, predecessor)

    assert binding["snapshot"]["head_sha"] == pending.head_sha
    assert binding["predecessor"]["fix_commits"] == []
    assert binding["predecessor"]["consumed_rounds"] == 1
    assert binding["max_rounds"] == 2
    assert binding["same_head"] == {
        "head_sha": pending.head_sha,
        "stop_reason": "INTEGRITY_ERROR",
        "unsealed_reviewers": [
            {
                "reviewer": "B", "attempt_count": 1, "last_error": "REVIEWER_FAILED",
                "rejected_answers": 0,
                "unconfirmed_fixes": [],
            },
            {
                "reviewer": "C", "attempt_count": 0, "last_error": None,
                "rejected_answers": 0,
                "unconfirmed_fixes": [],
            },
        ],
        "required_choice": _SAME_HEAD_CHOICE,
    }


@pytest.mark.parametrize("choice", (
    "후속 심사 승인", "successor review approved", "main 전진 후속 심사 승인",
))
def test_same_head_successor_rejects_every_other_consent(git_repo, choice):
    predecessor = _grant(git_repo)
    _begin(git_repo, predecessor)
    _stop_for_integrity(git_repo, predecessor)
    binding = _same_head_preview(git_repo, predecessor)
    before = _review_layout(git_repo)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_CONSENT_REQUIRED$"):
        _same_head_successor(git_repo, predecessor, binding, choice=choice)
    assert _review_layout(git_repo) == before


def test_same_head_consent_cannot_authorize_a_changed_head(git_repo):
    predecessor, _head, binding = _integrity_stopped_with_fix(git_repo)
    assert "same_head" not in binding
    before = _review_layout(git_repo)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_CONSENT_REQUIRED$"):
        _same_head_successor(git_repo, predecessor, binding)
    assert _review_layout(git_repo) == before


def test_same_head_successor_retains_evidence_and_requires_fresh_pass(git_repo):
    predecessor = _grant(git_repo)
    pending = _begin(git_repo, predecessor)
    sealed = _seal(git_repo, pending, "A")
    _stop_for_integrity(git_repo, predecessor)
    old_store = (git_repo / ".review/auto-runs.json").read_bytes()
    old_verdict = (git_repo / ".review/verdict.json").read_bytes()

    successor = _same_head_successor(
        git_repo, predecessor, _same_head_preview(git_repo, predecessor),
    )

    archive = git_repo / ".review/auto-run-predecessors" / predecessor["id"]

    def assert_retained():
        assert (archive / "auto-runs.json").read_bytes() == old_store
        assert (archive / "canonical/verdict.json").read_bytes() == old_verdict
        assert (archive / "canonical/inbox/round-1/A.json").read_bytes() == sealed

    assert_retained()
    assert successor["max_rounds"] == 2
    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block

    fresh = _begin(git_repo, successor)
    assert fresh.head_sha == pending.head_sha
    assert {slot.status for slot in fresh.reviewers.values()} == {"pending"}
    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block
    assert _submit_round(
        git_repo, fresh.snapshot, round_number=1, fail=False,
    ).gate.status.value == "pass"
    assert not evaluate_gate(git_repo, COMMAND, runtime="codex").block
    assert_retained()


@pytest.mark.parametrize(("round_number", "reviewer", "severity"), (
    (1, "A", "CRITICAL"), (1, "A", "HIGH"), (1, "B", "HIGH"), (1, "C", "HIGH"),
    (2, "A", "HIGH"), (2, "B", "CRITICAL"),
))
def test_same_head_successor_refuses_a_sealed_blocker(
    git_repo, round_number, reviewer, severity,
):
    predecessor = _grant(git_repo)
    pending = _begin_pending_round(git_repo, predecessor, round_number)
    _seal(git_repo, pending, reviewer, "LOW", severity)
    _stop_for_integrity(git_repo, predecessor)
    before = _review_layout(git_repo)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED$"):
        _same_head_preview(git_repo, predecessor)
    assert _review_layout(git_repo) == before


def test_same_head_successor_refuses_a_sealed_unverified_claim(git_repo):
    predecessor = _grant(git_repo)
    pending = _begin(git_repo, predecessor)
    # Finalizing this report would be INCONCLUSIVE, so a restart would discard that result.
    _seal(git_repo, pending, "B", claims=({
        "id": "B-R1-C001",
        "statement": "The required environment was unavailable.",
        "result": "unverified",
        "execution_ids": [],
        "reason": "UNAVAILABLE: the test target was unavailable.",
    },))
    _stop_for_integrity(git_repo, predecessor)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED$"):
        _same_head_preview(git_repo, predecessor)


@pytest.mark.parametrize(("result", "code"), (
    ("refuted", "REFUTED_CLAIM_REQUIRES_BLOCKER"), ("unverified", "UNVERIFIED_REASON_INVALID"),
))
def test_same_head_successor_refuses_a_rejected_answer_with_an_open_claim(git_repo, result, code):
    predecessor = _grant(git_repo)
    pending = _begin(git_repo, predecessor)
    refuted = result == "refuted"
    raw = _report_bytes(
        pending, "B",
        executions=(execution("B-R1-E001"),) if refuted else (),
        claims=({
            "id": "B-R1-C001",
            "statement": "The commit message says every test passed.",
            "result": result,
            "execution_ids": ["B-R1-E001"] if refuted else [],
            "reason": "" if refuted else "The environment was missing.",
        },),
    )
    with pytest.raises(SchemaError, match=f"^{code}$"):
        submit_reviewer_report(
            git_repo, reviewer=Reviewer.B, raw=raw, now=NOW, captures=honest_captures(git_repo, raw),
        )
    # A later operational failure replaces last_error but not the kept answer.
    verdict_store.record_reviewer_failure(
        git_repo, reviewer=Reviewer.B, reason_code="REVIEWER_FAILED",
    )
    _stop_for_integrity(git_repo, predecessor)
    before = _review_layout(git_repo)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED$"):
        _same_head_preview(git_repo, predecessor)
    assert _review_layout(git_repo) == before


def _begin_round_two_with_a_rebuttal(repo, run):
    """Fail round 1 with two blockers, fix the first, rebut the second, and begin round 2."""
    first = _begin(repo, run)
    _seal(repo, first, "A", "HIGH", "HIGH")
    for reviewer in "BC":
        _seal(repo, first, reviewer)
    assert finalize_round(repo, now=NOW).gate.status.value == "fail"
    fix = _commit(repo, "fix one of two blockers")
    decisions = write_json(
        repo / ".review/inbox/round-1/decisions.json",
        [{
            "id": f"D-R1-A-{index:03d}",
            "finding_ref": {"round": 1, "id": f"A-R1-{index:03d}", "reviewer": "A"},
            "disposition": disposition,
            "rationale": "Independent evidence for this decision.",
            "executions": [execution(f"D-R1-E{index:03d}")],
        } for index, disposition in enumerate(("fixed", "rebutted"), 1)],
    )
    return begin_round(
        repo, base="master", runtime="codex", round_number=2,
        decisions_path=decisions, auto_run_id=run["id"],
        expected_head=fix, fix_commits=(fix,), now=NOW,
    )


def test_same_head_successor_refuses_a_rebuttal_its_reviewer_has_not_accepted(git_repo):
    predecessor = _grant(git_repo)
    pending = _begin_round_two_with_a_rebuttal(git_repo, predecessor)
    for reviewer in "BC":
        _seal(git_repo, pending, reviewer)
    _stop_for_integrity(git_repo, predecessor)
    before = _review_layout(git_repo)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED$"):
        _same_head_preview(git_repo, predecessor)
    assert _review_layout(git_repo) == before


def test_same_head_successor_allows_a_rebuttal_its_reviewer_accepted(git_repo):
    predecessor = _grant(git_repo)
    pending = _begin_round_two_with_a_rebuttal(git_repo, predecessor)
    _seal(git_repo, pending, "A", prior_decisions=[
        {"decision_id": f"D-R1-A-{index:03d}", "outcome": "accepted", "replacement_finding_id": None}
        for index in (1, 2)
    ])
    _stop_for_integrity(git_repo, predecessor)

    same_head = _same_head_preview(git_repo, predecessor)["same_head"]
    assert [item["reviewer"] for item in same_head["unsealed_reviewers"]] == ["B", "C"]


def test_same_head_successor_discloses_a_fix_its_reviewer_has_not_accepted(git_repo):
    predecessor = _grant(git_repo)
    _begin_pending_round(git_repo, predecessor, 2)
    _stop_for_integrity(git_repo, predecessor)

    assert {
        item["reviewer"]: item["unconfirmed_fixes"]
        for item in _same_head_preview(git_repo, predecessor)["same_head"]["unsealed_reviewers"]
    } == {"A": ["A-R1-001"], "B": [], "C": []}


def test_refused_same_head_round_can_finish_without_a_candidate_change(git_repo):
    """The documented remedy for an open claim or rebuttal: submit the missing reports and finalize."""
    predecessor = _grant(git_repo)
    pending = _begin(git_repo, predecessor)
    _seal(git_repo, pending, "B", claims=({
        "id": "B-R1-C001",
        "statement": "The required environment was unavailable.",
        "result": "unverified",
        "execution_ids": [],
        "reason": "UNAVAILABLE: the test target was unavailable.",
    },))
    _stop_for_integrity(git_repo, predecessor)
    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED$"):
        _same_head_preview(git_repo, predecessor)

    for reviewer in "AC":
        _seal(git_repo, pending, reviewer)
    assert finalize_round(git_repo, now=NOW).gate.status.value == "inconclusive"
    options = {"base": "master", "runtime": "codex", "round_number": 1, "now": NOW}
    with pytest.raises(SchemaError, match="^RE_REVIEW_GRANT_REQUIRED$"):
        begin_round(git_repo, **options)
    preview = round_grant.preview_grant_binding(git_repo, **options)
    round_grant.record_grant(
        git_repo, expected_verdict_sha256=preview["verdict_sha256"],
        expected_binding_sha256=preview["binding_sha256"],
        reason="빠진 증거를 확보했다", channel="relayed", **options,
    )
    again = begin_round(git_repo, **options)
    assert again.head_sha == pending.head_sha
    assert _submit_round(
        git_repo, again.snapshot, round_number=1, fail=False,
    ).gate.status.value == "pass"


def test_same_head_successor_recovers_from_an_interrupted_attempt_record(git_repo):
    predecessor = _grant(git_repo)
    pending = _begin(git_repo, predecessor)
    with pytest.raises(SchemaError, match="^JSON_INVALID$"):
        submit_reviewer_report(git_repo, reviewer=Reviewer.B, raw=b"x", now=NOW, captures=())
    # The raw answer is written before its metadata, so an interruption leaves only the former.
    (git_repo / ".review/attempts/round-1/B/attempt-1.meta.json").unlink()
    _stop_for_integrity(git_repo, predecessor)
    with pytest.raises(SchemaError, match="^ATTEMPT_EVIDENCE_UNSAFE$"):
        _same_head_preview(git_repo, predecessor)

    _seal(git_repo, pending, "B")
    same_head = _same_head_preview(git_repo, predecessor)["same_head"]
    assert [item["reviewer"] for item in same_head["unsealed_reviewers"]] == ["A", "C"]


@pytest.mark.parametrize(("wrapper", "code"), (
    (b"%s", "EXECUTION_UNATTESTED"), (b"Report:\n```json\n%s\n```\n", "JSON_INVALID"),
), ids=("exact", "fenced"))
def test_same_head_successor_refuses_a_rejected_answer_with_a_blocker(
    git_repo, wrapper, code,
):
    predecessor = _grant(git_repo)
    pending = _begin(git_repo, predecessor)
    raw = wrapper % _report_bytes(pending, "B", "CRITICAL")
    with pytest.raises(SchemaError, match=f"^{code}$"):
        submit_reviewer_report(
            git_repo, reviewer=Reviewer.B, raw=raw, now=NOW, captures=(),
        )
    # A later operational failure replaces last_error but not the kept answer.
    verdict_store.record_reviewer_failure(
        git_repo, reviewer=Reviewer.B, reason_code="REVIEWER_FAILED",
    )
    _stop_for_integrity(git_repo, predecessor)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED$"):
        _same_head_preview(git_repo, predecessor)


@pytest.mark.parametrize("raw", (b"not json CRITICAL", None), ids=("unreadable", "clean"))
def test_same_head_successor_discloses_other_rejected_answers(git_repo, raw):
    predecessor = _grant(git_repo)
    pending = _begin(git_repo, predecessor)
    with pytest.raises(SchemaError):
        submit_reviewer_report(
            git_repo, reviewer=Reviewer.B, now=NOW, captures=(),
            raw=_report_bytes(pending, "B", "LOW") if raw is None else raw,
        )
    _stop_for_integrity(git_repo, predecessor)

    disclosed = {
        item["reviewer"]: item["rejected_answers"]
        for item in _same_head_preview(git_repo, predecessor)["same_head"]["unsealed_reviewers"]
    }
    assert disclosed == {"A": 0, "B": 1, "C": 0}


@pytest.mark.parametrize(("round_number", "reviewer"), ((1, "A"), (1, "B"), (2, "C")))
def test_same_head_successor_refuses_a_stored_report_that_was_never_sealed(
    git_repo, monkeypatch, round_number, reviewer,
):
    predecessor = _grant(git_repo)
    pending = _begin_pending_round(git_repo, predecessor, round_number)

    def interrupted(*_args, **_kwargs):
        raise SchemaError("VERDICT_WRITE_FAILED")

    with monkeypatch.context() as patch:
        patch.setattr(verdict_store, "_atomic_write", interrupted)
        with pytest.raises(SchemaError, match="^VERDICT_WRITE_FAILED$"):
            _seal(git_repo, pending, reviewer, "HIGH")
    assert (git_repo / f".review/inbox/round-{round_number}/{reviewer}.json").is_file()
    assert read_verdict(git_repo).reviewers[reviewer].status == "pending"
    _stop_for_integrity(git_repo, predecessor)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_REPORT_UNSEALED$"):
        _same_head_preview(git_repo, predecessor)

    # Resubmitting recovers the stored bytes, not the new ones, so the finding still blocks.
    _seal(git_repo, pending, reviewer)
    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED$"):
        _same_head_preview(git_repo, predecessor)


def test_same_head_successor_refuses_a_head_that_already_failed(git_repo):
    predecessor = _grant(git_repo)
    first = _begin(git_repo, predecessor)
    assert _submit_round(
        git_repo, first.snapshot, round_number=1, fail=True,
    ).gate.status.value == "fail"
    decisions = write_json(
        git_repo / ".review/inbox/round-1/decisions.json",
        [{
            "id": "D-R1-A-001",
            "finding_ref": {"round": 1, "id": "A-R1-001", "reviewer": "A"},
            "disposition": "rebutted",
            "rationale": "New independent evidence.",
            "executions": [
                {**execution("D-R1-E001"), "command": "python3 -m pytest rebuttal_probe.py"},
            ],
        }],
    )
    second = begin_round(
        git_repo, base="master", runtime="codex", round_number=2,
        decisions_path=decisions, auto_run_id=predecessor["id"],
        expected_head=first.head_sha, fix_commits=(), now=NOW,
    )
    assert second.head_sha == first.head_sha
    # The accepted rebuttal leaves only the earlier verdict on this HEAD to refuse the restart.
    _seal(git_repo, second, "A")
    _stop_for_integrity(git_repo, predecessor)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED$"):
        _same_head_preview(git_repo, predecessor)


@pytest.mark.parametrize("phase", ("prepared", "stored"))
def test_interrupted_same_head_grant_resumes_only_with_its_own_consent(git_repo, phase):
    predecessor = _grant(git_repo)
    _begin(git_repo, predecessor)
    _stop_for_integrity(git_repo, predecessor)
    binding = _same_head_preview(git_repo, predecessor)
    reached = []

    def interrupt(current):
        reached.append(current)
        if current == phase:
            raise RuntimeError("interrupted transition")

    with pytest.raises(RuntimeError, match="^interrupted transition$"):
        _same_head_successor(git_repo, predecessor, binding, hook=interrupt)
    assert reached[-1] == phase
    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_CONSENT_REQUIRED$"):
        _same_head_successor(git_repo, predecessor, binding, choice="후속 심사 승인")

    successor = _same_head_successor(git_repo, predecessor, binding)
    assert successor["binding"] == binding
    assert auto_run.status(git_repo, auto_run_id=successor["id"])["status"] == "granted"


def test_same_head_successors_share_the_three_round_cap(git_repo):
    run = _grant(git_repo)
    for consumed, run_id in ((1, "5" * 32), (2, "6" * 32)):
        _begin(git_repo, run)
        _stop_for_integrity(git_repo, run)
        binding = _same_head_preview(git_repo, run)
        assert binding["predecessor"]["consumed_rounds"] == consumed
        assert binding["max_rounds"] == 3 - consumed
        run = _same_head_successor(git_repo, run, binding, run_id=run_id)
    _begin(git_repo, run)
    _stop_for_integrity(git_repo, run)

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_BUDGET_EXHAUSTED$"):
        _same_head_preview(git_repo, run)


def test_empty_commit_is_still_not_a_successor_target(git_repo):
    predecessor = _grant(git_repo)
    _begin(git_repo, predecessor)
    _stop_for_integrity(git_repo, predecessor)
    subprocess.run(
        ["/usr/bin/git", "-C", str(git_repo), "commit", "--allow-empty", "-qm", "empty"],
        check=True,
    )

    with pytest.raises(SchemaError, match="^AUTO_RUN_NO_PROGRESS$"):
        _same_head_preview(git_repo, predecessor)


def test_same_head_successor_carries_the_main_advance_obligation(git_repo, monkeypatch):
    original, fix_head = _integrity_stopped_with_main_fix(git_repo)
    _old_base, new_base, final_head = _advance_main_and_integrate(git_repo, original, fix_head)
    monkeypatch.setattr(auto_run, "_remote_main_oid", lambda *_args: new_base)
    approval = _same_head_preview(git_repo, original, base="main")
    assert "same_head" not in approval
    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_CONSENT_REQUIRED$"):
        _main_advance_successor(git_repo, original, approval, choice=_SAME_HEAD_CHOICE)
    advanced = _main_advance_successor(git_repo, original, approval)
    begin_round(
        git_repo, base="main", runtime="codex", round_number=1,
        auto_run_id=advanced["id"], expected_head=final_head, now=NOW,
    )
    _stop_for_integrity(git_repo, advanced)

    with monkeypatch.context() as patch:
        patch.setattr(auto_run, "_remote_main_oid", lambda *_args: "0" * 40)
        with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_BASE_UNVERIFIED$"):
            _same_head_preview(git_repo, advanced, base="main")
    binding = _same_head_preview(git_repo, advanced, base="main")
    assert binding["base_advance"] == advanced["binding"]["base_advance"]
    assert binding["same_head"]["head_sha"] == final_head
    assert binding["max_rounds"] == 1
    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_CONSENT_REQUIRED$"):
        _same_head_successor(
            git_repo, advanced, binding, base="main", choice="main 전진 후속 심사 승인",
        )
    successor = _same_head_successor(git_repo, advanced, binding, base="main")
    pending = begin_round(
        git_repo, base="main", runtime="codex", round_number=1,
        auto_run_id=successor["id"], expected_head=final_head, now=NOW,
    )
    assert _submit_main_advance_round(git_repo, pending, binding).gate.status.value == "pass"


def test_same_head_successor_does_not_absorb_a_newer_main(git_repo, monkeypatch):
    predecessor, fix_head = _integrity_stopped_with_main_fix(git_repo)
    _old_base, new_base, _final = _advance_main_and_integrate(git_repo, predecessor, fix_head)
    monkeypatch.setattr(auto_run, "_remote_main_oid", lambda *_args: new_base)
    stopped_head = predecessor["binding"]["snapshot"]["head_sha"]
    subprocess.run(
        ["/usr/bin/git", "-C", str(git_repo), "switch", "-q", "-C", "feature", stopped_head],
        check=True,
    )

    with pytest.raises(SchemaError, match="^AUTO_RUN_SUCCESSOR_BINDING_CHANGED$"):
        _same_head_preview(git_repo, predecessor, base="main")


def test_successor_cli_dispatches_preview_and_explicit_grant(
    git_repo, monkeypatch, capsys,
):
    predecessor, _head, binding = _integrity_stopped_with_fix(git_repo)
    monkeypatch.chdir(git_repo)
    assert cli.main([
        "auto-run-successor-preview", "--auto-run", predecessor["id"],
        "--base", "master", "--runtime", "codex",
    ], wall_clock=NOW) == 0
    assert json.loads(capsys.readouterr().out)["binding_sha256"] == binding["binding_sha256"]
    assert cli.main([
        "auto-run-successor-grant", "--auto-run", predecessor["id"],
        "--base", "master", "--runtime", "codex",
        "--binding-sha256", binding["binding_sha256"],
        "--choice", "후속 심사 승인", "--reason", "명시적 후속 승인", "--relayed",
    ], wall_clock=NOW) == 0
    created = json.loads(capsys.readouterr().out)
    assert len(created["id"]) == 32
    assert auto_run.status(git_repo, auto_run_id=created["id"])["binding_sha256"] == binding["binding_sha256"]


def test_successor_candidate_cli_runs_in_separate_process_with_private_artifact_kinds(git_repo):
    predecessor, _head, _binding = _integrity_stopped_with_fix(git_repo)
    for name in ("attempts", "telemetry", "evidence"):
        directory = git_repo / ".review" / name
        directory.mkdir(mode=0o700, exist_ok=True)
        marker = directory / "synthetic-private.json"
        marker.write_text("{}", encoding="utf-8")
        marker.chmod(0o600)
    cli_path = Path(auto_run.__file__).with_name("cli.py")
    preview_result = subprocess.run(
        [
            sys.executable, str(cli_path), "auto-run-successor-preview",
            "--auto-run", predecessor["id"], "--base", "master",
            "--runtime", "codex",
        ],
        cwd=git_repo, text=True, capture_output=True, check=False,
    )
    assert preview_result.returncode == 0, preview_result.stderr
    preview = json.loads(preview_result.stdout)
    grant_result = subprocess.run(
        [
            sys.executable, str(cli_path), "auto-run-successor-grant",
            "--auto-run", predecessor["id"], "--base", "master",
            "--runtime", "codex", "--binding-sha256", preview["binding_sha256"],
            "--choice", "후속 심사 승인", "--reason", "별도 프로세스 승인",
            "--relayed",
        ],
        cwd=git_repo, text=True, capture_output=True, check=False,
    )
    assert grant_result.returncode == 0, grant_result.stderr
    created = json.loads(grant_result.stdout)
    archive = git_repo / ".review/auto-run-predecessors" / predecessor["id"] / "canonical"
    for name in ("attempts", "telemetry", "evidence"):
        marker = archive / name / "synthetic-private.json"
        assert marker.read_text(encoding="utf-8") == "{}"
        assert (marker.stat().st_mode & 0o777) == 0o600
    assert auto_run.status(git_repo, auto_run_id=created["id"])["id"] == created["id"]


def test_successor_uses_existing_review_lock(git_repo):
    predecessor, _head, binding = _integrity_stopped_with_fix(git_repo)
    with review_store.locked_review(git_repo, create=False):
        with pytest.raises(SchemaError, match="^STORE_LOCKED$"):
            _successor(git_repo, predecessor, binding)
    assert not (git_repo / ".review/auto-run-predecessors").exists()


def test_new_branch_can_receive_separate_automatic_consent(git_repo):
    grant = _grant(git_repo)
    auto_run.stop(git_repo, auto_run_id=grant["id"], reason="CANCELLED", now=NOW)
    subprocess.run(
        ["/usr/bin/git", "-C", str(git_repo), "checkout", "-qb", "separate-work"],
        check=True,
    )
    result = _replacement_grant(git_repo)
    assert result["status"] == "granted"
    assert len(json.loads((git_repo / ".review/auto-runs.json").read_bytes())["runs"]) == 2


@pytest.mark.parametrize("failure", ("store", "active"))
def test_stop_write_failure_preserves_authority_and_can_be_reconciled(
    git_repo, monkeypatch, failure,
):
    grant = _grant(git_repo)

    def fail(*_args, **_kwargs):
        raise SchemaError("INJECTED_WRITE_FAILURE")

    with monkeypatch.context() as patch:
        target = "_write_store_locked" if failure == "store" else "_remove_active_locked"
        patch.setattr(auto_run, target, fail)
        with pytest.raises(SchemaError, match="^INJECTED_WRITE_FAILURE$"):
            auto_run.stop(git_repo, auto_run_id=grant["id"], reason="CANCELLED", now=NOW)
    assert (git_repo / ".review/auto-run-active.json").exists()
    state = auto_run.status(git_repo, auto_run_id=grant["id"])
    assert state["status"] == ("granted" if failure == "store" else "stopped")
    reconciled = auto_run.stop(
        git_repo, auto_run_id=grant["id"], reason="USER_STOPPED", now=NOW,
    )
    assert reconciled["stop_reason"] == ("USER_STOPPED" if failure == "store" else "CANCELLED")
    assert not (git_repo / ".review/auto-run-active.json").exists()


@pytest.mark.parametrize("failure", ("archive", "store", "capacity", "active", "verdict"))
def test_interrupted_finalize_never_exposes_pass_and_can_retry(
    git_repo, monkeypatch, failure,
):
    grant = _grant(git_repo)
    pending = _begin(git_repo, grant)
    pending_path = git_repo / ".review/verdict.json"

    def fail(*_args, **_kwargs):
        raise SchemaError("INJECTED_WRITE_FAILURE")

    with monkeypatch.context() as patch:
        if failure == "archive":
            original = auto_run._archive_create

            def fail_after_verdict(directory, name, raw, maximum):
                if name == "A.json":
                    fail()
                return original(directory, name, raw, maximum)

            patch.setattr(auto_run, "_archive_create", fail_after_verdict)
        elif failure == "store":
            patch.setattr(auto_run, "_write_store_locked", fail)
        elif failure == "capacity":
            size = len((git_repo / ".review/auto-runs.json").read_bytes())
            patch.setattr(auto_run, "MAX_STORE_BYTES", size + 1)
        elif failure == "active":
            patch.setattr(auto_run, "_remove_active_locked", fail)
        else:
            original_write = verdict_store._atomic_write

            def fail_terminal(fd, verdict):
                if verdict.gate.status.value == "pass":
                    fail()
                return original_write(fd, verdict)

            patch.setattr(verdict_store, "_atomic_write", fail_terminal)
        with pytest.raises(SchemaError, match="INJECTED_WRITE_FAILURE|AUTO_RUN_TOO_LARGE"):
            _submit_round(git_repo, pending.snapshot, round_number=1, fail=False)

    assert read_verdict(git_repo).gate.status.value == "in_progress"
    assert json.loads(pending_path.read_bytes())["gate"]["status"] == "in_progress"
    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block
    if failure == "capacity":
        assert not (git_repo / f".review/auto-run-archive/{grant['id']}/round-1").exists()
    interrupted = auto_run.status(git_repo, auto_run_id=grant["id"])
    assert interrupted["current"] is not None or len(interrupted["rounds"]) == 1

    # A later wall clock must not make authentic orphaned archives unrecoverable.
    final = finalize_round(git_repo, now=lambda: "2026-09-01T00:00:10Z")
    assert final.gate.status.value == "pass"
    assert not evaluate_gate(git_repo, COMMAND, runtime="codex").block
    completed = auto_run.status(git_repo, auto_run_id=grant["id"])
    assert completed["status"] == "stopped"
    assert completed["stop_reason"] == "PASS"
    assert completed["current"] is None
    assert len(completed["rounds"]) == 1
    assert completed["rounds"][0]["verdict_sha256"] == hashlib.sha256(
        pending_path.read_bytes()
    ).hexdigest()
    assert not (git_repo / ".review/auto-run-active.json").exists()


def _interrupt_finalize(repo, monkeypatch, pending, *, round_number, failure):
    def fail(*_args, **_kwargs):
        raise SchemaError("INJECTED_WRITE_FAILURE")

    with monkeypatch.context() as patch:
        if failure == "store":
            patch.setattr(auto_run, "_write_store_locked", fail)
        else:
            original = auto_run._archive_create

            def fail_at_boundary(directory, name, raw, maximum):
                if name == failure:
                    fail()
                return original(directory, name, raw, maximum)

            patch.setattr(auto_run, "_archive_create", fail_at_boundary)
        with pytest.raises(SchemaError, match="^INJECTED_WRITE_FAILURE$"):
            _submit_round(repo, pending.snapshot, round_number=round_number, fail=False)


@pytest.mark.parametrize(("failure", "archived_names"), (
    ("verdict.json", ()),
    ("A.json", ("verdict.json",)),
    ("B.json", ("A.json", "verdict.json")),
    ("C.json", ("A.json", "B.json", "verdict.json")),
    ("store", ("A.json", "B.json", "C.json", "verdict.json")),
))
def test_successor_resumes_authenticated_interrupted_finalize_prefix(
    git_repo, monkeypatch, failure, archived_names,
):
    predecessor = _grant(git_repo)
    pending = _begin(git_repo, predecessor)
    _interrupt_finalize(
        git_repo, monkeypatch, pending, round_number=1, failure=failure,
    )
    round_dir = (
        git_repo / f".review/auto-run-archive/{predecessor['id']}/round-1"
    )
    assert tuple(sorted(path.name for path in round_dir.iterdir())) == archived_names
    preserved = {path.name: path.read_bytes() for path in round_dir.iterdir()}
    verdict_raw = (git_repo / ".review/verdict.json").read_bytes()

    auto_run.stop(
        git_repo, auto_run_id=predecessor["id"], reason="INTEGRITY_ERROR", now=NOW,
    )
    predecessor_store = (git_repo / ".review/auto-runs.json").read_bytes()
    successor_head = _commit(git_repo, f"fix after {failure} interruption")
    binding = auto_run.successor_preview(
        git_repo, predecessor_id=predecessor["id"], base="master",
        runtime="codex", now=NOW,
    )
    successor = _successor(git_repo, predecessor, binding)

    assert successor["max_rounds"] == predecessor["max_rounds"] - 1
    canonical = (
        git_repo / ".review/auto-run-predecessors" / predecessor["id"]
    )
    assert (canonical / "auto-runs.json").read_bytes() == predecessor_store
    assert (canonical / "canonical/verdict.json").read_bytes() == verdict_raw
    assert {path.name: path.read_bytes() for path in round_dir.iterdir()} == preserved

    resumed = begin_round(
        git_repo, base="master", runtime="codex", round_number=1,
        auto_run_id=successor["id"], expected_head=successor_head, now=NOW,
    )
    final = _submit_round(git_repo, resumed.snapshot, round_number=1, fail=False)
    assert final.gate.status.value == "pass"
    assert auto_run.status(git_repo, auto_run_id=successor["id"])["stop_reason"] == "PASS"
    assert {path.name: path.read_bytes() for path in round_dir.iterdir()} == preserved


@pytest.mark.parametrize("invalid", ("mismatched", "out-of-scope"))
def test_successor_rejects_invalid_interrupted_finalize_data(
    git_repo, monkeypatch, invalid,
):
    predecessor = _grant(git_repo)
    pending = _begin(git_repo, predecessor)
    _interrupt_finalize(
        git_repo, monkeypatch, pending, round_number=1, failure="A.json",
    )
    auto_run.stop(
        git_repo, auto_run_id=predecessor["id"], reason="INTEGRITY_ERROR", now=NOW,
    )
    _commit(git_repo, "fix before invalid retained evidence")
    round_dir = (
        git_repo / f".review/auto-run-archive/{predecessor['id']}/round-1"
    )
    target = round_dir / ("verdict.json" if invalid == "mismatched" else "B.json")
    raw = (
        b"{}\n" if invalid == "mismatched"
        else (git_repo / ".review/inbox/round-1/B.json").read_bytes()
    )
    target.write_bytes(raw)
    target.chmod(0o600)
    store_path = git_repo / ".review/auto-runs.json"
    verdict_path = git_repo / ".review/verdict.json"
    store_before = store_path.read_bytes()
    verdict_before = verdict_path.read_bytes()

    with pytest.raises(
        SchemaError,
        match="^AUTO_RUN_ARCHIVE_UNSAFE$",
    ):
        auto_run.successor_preview(
            git_repo, predecessor_id=predecessor["id"], base="master",
            runtime="codex", now=NOW,
        )
    assert store_path.read_bytes() == store_before
    assert verdict_path.read_bytes() == verdict_before
    assert not (git_repo / ".review/auto-run-predecessors").exists()


def test_successor_preserves_completed_history_after_later_round_interruption(
    git_repo, monkeypatch,
):
    predecessor = _grant(git_repo)
    first = _begin(git_repo, predecessor)
    _submit_round(git_repo, first.snapshot, round_number=1, fail=True)
    fix = _commit(git_repo, "first bounded fix")
    decisions = write_json(
        git_repo / ".review/inbox/round-1/decisions.json",
        [{
            "id": "D-R1-A-001",
            "finding_ref": {"round": 1, "id": "A-R1-001", "reviewer": "A"},
            "disposition": "fixed",
            "rationale": "Covered by a focused regression.",
            "executions": [execution("D-R1-E001")],
        }],
    )
    second = begin_round(
        git_repo, base="master", runtime="codex", round_number=2,
        decisions_path=decisions, auto_run_id=predecessor["id"],
        expected_head=fix, fix_commits=(fix,), now=NOW,
    )
    _interrupt_finalize(
        git_repo, monkeypatch, second, round_number=2, failure="A.json",
    )
    archive = git_repo / f".review/auto-run-archive/{predecessor['id']}"
    preserved = {
        path.relative_to(archive).as_posix(): path.read_bytes()
        for path in archive.rglob("*") if path.is_file()
    }

    auto_run.stop(
        git_repo, auto_run_id=predecessor["id"], reason="INTEGRITY_ERROR", now=NOW,
    )
    successor_head = _commit(git_repo, "second bounded fix")
    binding = auto_run.successor_preview(
        git_repo, predecessor_id=predecessor["id"], base="master",
        runtime="codex", now=NOW,
    )
    successor = _successor(git_repo, predecessor, binding)
    assert successor["max_rounds"] == 1

    resumed = begin_round(
        git_repo, base="master", runtime="codex", round_number=1,
        auto_run_id=successor["id"], expected_head=successor_head, now=NOW,
    )
    final = _submit_round(git_repo, resumed.snapshot, round_number=1, fail=False)
    assert final.gate.status.value == "pass"
    assert {
        path.relative_to(archive).as_posix(): path.read_bytes()
        for path in archive.rglob("*") if path.is_file()
    } == preserved


@pytest.mark.parametrize("reviewer", ("A", "B"))
def test_finalize_reauthenticates_report_bytes_before_archiving(
    git_repo, monkeypatch, reviewer,
):
    grant = _grant(git_repo)
    pending = _begin(git_repo, grant)
    report_path = git_repo / f".review/inbox/round-1/{reviewer}.json"
    original_finalize = auto_run.finalize_locked
    original_raw = None

    def tamper_after_report_authentication(*args, **kwargs):
        nonlocal original_raw
        original_raw = report_path.read_bytes()
        report_path.write_bytes(original_raw + b"\n")
        return original_finalize(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(auto_run, "finalize_locked", tamper_after_report_authentication)
        with pytest.raises(SchemaError, match="^REPORT_BYTES_MISMATCH$"):
            _submit_round(git_repo, pending.snapshot, round_number=1, fail=False)

    assert original_raw is not None
    assert read_verdict(git_repo).gate.status.value == "in_progress"
    assert auto_run.status(git_repo, auto_run_id=grant["id"])["rounds"] == []
    assert not (
        git_repo / f".review/auto-run-archive/{grant['id']}/round-1"
    ).exists()

    report_path.write_bytes(original_raw)
    assert finalize_round(git_repo, now=NOW).gate.status.value == "pass"
    completed = auto_run.status(git_repo, auto_run_id=grant["id"])
    assert len(completed["rounds"]) == 1


@pytest.mark.parametrize("name", ("verdict", "A"))
def test_completed_ledger_retry_rejects_changed_archive(git_repo, monkeypatch, name):
    grant = _grant(git_repo)
    pending = _begin(git_repo, grant)
    original = verdict_store._atomic_write

    def fail_terminal(fd, verdict):
        if verdict.gate.status.value == "pass":
            raise SchemaError("INJECTED_WRITE_FAILURE")
        return original(fd, verdict)

    with monkeypatch.context() as patch:
        patch.setattr(verdict_store, "_atomic_write", fail_terminal)
        with pytest.raises(SchemaError, match="^INJECTED_WRITE_FAILURE$"):
            _submit_round(git_repo, pending.snapshot, round_number=1, fail=False)
    archive = git_repo / f".review/auto-run-archive/{grant['id']}/round-1/{name}.json"
    archive.write_bytes(b"[]")
    with pytest.raises(SchemaError, match="^AUTO_RUN_ARCHIVE_UNSAFE$"):
        finalize_round(git_repo, now=NOW)
    assert read_verdict(git_repo).gate.status.value == "in_progress"
    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block
    assert len(auto_run.status(git_repo)["rounds"]) == 1


@pytest.mark.parametrize("orphan", ("exact", "different", "public", "symlink"))
def test_decision_archive_after_store_failure_is_authenticated_on_retry(
    git_repo, monkeypatch, orphan,
):
    grant = _grant(git_repo)
    first = _begin(git_repo, grant)
    _submit_round(git_repo, first.snapshot, round_number=1, fail=True)
    fix = _commit(git_repo, "fix")
    decisions = write_json(
        git_repo / ".review/inbox/round-1/decisions.json",
        [{
            "id": "D-R1-A-001",
            "finding_ref": {"round": 1, "id": "A-R1-001", "reviewer": "A"},
            "disposition": "fixed",
            "rationale": "Covered by a new regression test.",
            "executions": [execution("D-R1-E001")],
        }],
    )
    arguments = dict(
        base="master", runtime="codex", round_number=2,
        decisions_path=decisions, auto_run_id=grant["id"],
        expected_head=fix, fix_commits=(fix,), now=NOW,
    )

    def fail(*_args, **_kwargs):
        raise SchemaError("INJECTED_WRITE_FAILURE")

    before = (git_repo / ".review/auto-runs.json").read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(auto_run, "_write_store_locked", fail)
        with pytest.raises(SchemaError, match="^INJECTED_WRITE_FAILURE$"):
            begin_round(git_repo, **arguments)
    archive = git_repo / f".review/auto-run-archive/{grant['id']}/round-1/decisions.json"
    assert archive.read_bytes() == decisions.read_bytes()
    assert (git_repo / ".review/auto-runs.json").read_bytes() == before
    if orphan == "different":
        archive.write_bytes(b"[]")
    elif orphan == "public":
        archive.chmod(0o644)
    elif orphan == "symlink":
        archive.unlink()
        archive.symlink_to(decisions)
    if orphan != "exact":
        with pytest.raises(SchemaError, match="^AUTO_RUN_ARCHIVE_(UNSAFE|EXISTS)$"):
            begin_round(git_repo, **arguments)
        assert (git_repo / ".review/auto-runs.json").read_bytes() == before
        assert read_verdict(git_repo).gate.status.value == "fail"
    else:
        recovered = begin_round(git_repo, **arguments)
        assert recovered.round == 2
        state = auto_run.status(git_repo, auto_run_id=grant["id"])
        assert state["status"] == "begin_reserved"
        assert len(state["rounds"]) == 1
        assert state["current"]["round"] == 2
        assert archive.read_bytes() == decisions.read_bytes()


def _next_auto_round(repo, grant, round_number):
    fix = _commit(repo, f"fix for round {round_number}")
    prior_round = round_number - 1
    decisions = write_json(
        repo / f".review/inbox/round-{prior_round}/decisions.json",
        [{
            "id": f"D-R{prior_round}-A-001",
            "finding_ref": {
                "round": prior_round, "id": f"A-R{prior_round}-001", "reviewer": "A",
            },
            "disposition": "fixed", "rationale": "Covered by a new regression test.",
            "executions": [execution(f"D-R{prior_round}-E001")],
        }],
    )
    return begin_round(
        repo, base="master", runtime="codex", round_number=round_number,
        decisions_path=decisions, auto_run_id=grant["id"], expected_head=fix,
        fix_commits=(fix,), now=NOW,
    )


@pytest.mark.parametrize("ledger_committed", (False, True))
@pytest.mark.parametrize("damage", ("missing", "changed", "public", "symlink", "directory", "owner", "parent"))
def test_terminal_publication_authenticates_decision_archive(
    git_repo, monkeypatch, ledger_committed, damage,
):
    grant = _grant(git_repo)
    first = _begin(git_repo, grant)
    _submit_round(git_repo, first.snapshot, round_number=1, fail=True)
    second = _next_auto_round(git_repo, grant, 2)
    if ledger_committed:
        original = verdict_store._atomic_write

        def fail_terminal(fd, verdict):
            if verdict.round == 2 and verdict.gate.status.value != "in_progress":
                raise SchemaError("INJECTED_WRITE_FAILURE")
            return original(fd, verdict)

        with monkeypatch.context() as patch:
            patch.setattr(verdict_store, "_atomic_write", fail_terminal)
            with pytest.raises(SchemaError, match="^INJECTED_WRITE_FAILURE$"):
                _submit_round(git_repo, second.snapshot, round_number=2, fail=False)
    archive = git_repo / f".review/auto-run-archive/{grant['id']}/round-1/decisions.json"
    original_bytes = archive.read_bytes()
    before = (git_repo / ".review/auto-runs.json").read_bytes()
    with monkeypatch.context() as patch:
        if damage == "missing":
            archive.unlink()
        elif damage == "changed":
            archive.write_bytes(b"[]")
        elif damage == "public":
            archive.chmod(0o644)
        elif damage == "symlink":
            archive.unlink()
            archive.symlink_to(git_repo / ".review/inbox/round-1/decisions.json")
        elif damage == "directory":
            archive.unlink()
            archive.mkdir(mode=0o700)
        elif damage == "parent":
            archive.parent.rename(archive.parent.with_name("retained-round-1"))
        else:
            target = archive.stat()
            original_fstat = os.fstat

            def different_owner(fd):
                info = original_fstat(fd)
                if (info.st_dev, info.st_ino) == (target.st_dev, target.st_ino):
                    fields = list(info)
                    fields[4] = info.st_uid + 1
                    return os.stat_result(fields)
                return info

            patch.setattr(review_store.os, "fstat", different_owner)
        with pytest.raises(SchemaError, match="^AUTO_RUN_ARCHIVE_UNSAFE$"):
            if ledger_committed:
                finalize_round(git_repo, now=NOW)
            else:
                _submit_round(git_repo, second.snapshot, round_number=2, fail=False)
        assert read_verdict(git_repo).gate.status.value == "in_progress"
        assert evaluate_gate(git_repo, COMMAND, runtime="codex").block
        assert (git_repo / ".review/auto-runs.json").read_bytes() == before
        if damage == "parent":
            assert not archive.parent.exists()
    # Exact evidence restoration allows the same pending lifecycle to finish.
    if damage == "parent":
        archive.parent.with_name("retained-round-1").rename(archive.parent)
    elif damage in {"missing", "changed", "public"}:
        archive.write_bytes(original_bytes)
        archive.chmod(0o600)
    elif damage == "symlink":
        archive.unlink()
        archive.write_bytes(original_bytes)
        archive.chmod(0o600)
    elif damage == "directory":
        archive.rmdir()
        archive.write_bytes(original_bytes)
        archive.chmod(0o600)
    assert finalize_round(git_repo, now=NOW).gate.status.value == "pass"
    assert len(auto_run.status(git_repo)["rounds"]) == 2


@pytest.mark.parametrize("archive_name", ("decisions", "verdict", "A"))
def test_third_round_revalidates_earlier_round_evidence(git_repo, archive_name):
    grant = _grant(git_repo)
    first = _begin(git_repo, grant)
    _submit_round(git_repo, first.snapshot, round_number=1, fail=True)
    second = _next_auto_round(git_repo, grant, 2)
    _submit_round(git_repo, second.snapshot, round_number=2, fail=True)
    third = _next_auto_round(git_repo, grant, 3)
    archive = git_repo / f".review/auto-run-archive/{grant['id']}/round-1/{archive_name}.json"
    archive.write_bytes(b"[]")
    with pytest.raises(SchemaError, match="^AUTO_RUN_ARCHIVE_UNSAFE$"):
        _submit_round(git_repo, third.snapshot, round_number=3, fail=False)
    assert read_verdict(git_repo).gate.status.value == "in_progress"
    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block
    assert len(auto_run.status(git_repo)["rounds"]) == 2


@pytest.mark.parametrize("ledger_committed", (False, True))
def test_final_archive_check_follows_store_and_marker_writes(
    git_repo, monkeypatch, ledger_committed,
):
    grant = _grant(git_repo)
    first = _begin(git_repo, grant)
    _submit_round(git_repo, first.snapshot, round_number=1, fail=True)
    second = _next_auto_round(git_repo, grant, 2)
    if ledger_committed:
        original_write = verdict_store._atomic_write

        def fail_terminal(fd, verdict):
            if verdict.round == 2 and verdict.gate.status.value == "pass":
                raise SchemaError("INJECTED_WRITE_FAILURE")
            return original_write(fd, verdict)

        with monkeypatch.context() as patch:
            patch.setattr(verdict_store, "_atomic_write", fail_terminal)
            with pytest.raises(SchemaError, match="^INJECTED_WRITE_FAILURE$"):
                _submit_round(git_repo, second.snapshot, round_number=2, fail=False)
    archive = git_repo / f".review/auto-run-archive/{grant['id']}/round-1/decisions.json"
    original_remove = auto_run._remove_active_locked

    def remove_then_damage(fd, run_id):
        original_remove(fd, run_id)
        archive.write_bytes(b"[]")

    monkeypatch.setattr(auto_run, "_remove_active_locked", remove_then_damage)
    with pytest.raises(SchemaError, match="^AUTO_RUN_ARCHIVE_UNSAFE$"):
        if ledger_committed:
            finalize_round(git_repo, now=NOW)
        else:
            _submit_round(git_repo, second.snapshot, round_number=2, fail=False)
    assert read_verdict(git_repo).gate.status.value == "in_progress"
    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block


@pytest.mark.parametrize("tampering", ("traversal", "subset", "duplicate", "unexpected"))
def test_archive_reviewers_must_match_bound_verdict_policy(git_repo, monkeypatch, tampering):
    grant = _grant(git_repo)
    pending = _begin(git_repo, grant)
    original = verdict_store._atomic_write

    def fail_terminal(fd, verdict):
        if verdict.gate.status.value == "pass":
            raise SchemaError("INJECTED_WRITE_FAILURE")
        return original(fd, verdict)

    with monkeypatch.context() as patch:
        patch.setattr(verdict_store, "_atomic_write", fail_terminal)
        with pytest.raises(SchemaError, match="^INJECTED_WRITE_FAILURE$"):
            _submit_round(git_repo, pending.snapshot, round_number=1, fail=False)
    path = git_repo / ".review/auto-runs.json"
    store = json.loads(path.read_bytes())
    run = store["runs"][0]
    archive = git_repo / f".review/auto-run-archive/{grant['id']}/round-1/A.json"
    if tampering == "duplicate":
        run["binding"]["active_reviewers"].append("A")
    elif tampering == "subset":
        run["binding"]["active_reviewers"].remove("A")
        del run["rounds"][0]["report_sha256"]["A"]
        archive.unlink()
    else:
        key = "../../../inbox/round-1/A" if tampering == "traversal" else "Z"
        run["binding"]["active_reviewers"][0] = key
        hashes = run["rounds"][0]["report_sha256"]
        hashes[key] = hashes.pop("A")
        if tampering == "traversal":
            archive.unlink()
        else:
            archive.rename(archive.with_name("Z.json"))
    path.write_text(json.dumps(store))
    with pytest.raises(SchemaError, match="^AUTO_RUN_STATE_INCONSISTENT$"):
        finalize_round(git_repo, now=NOW)
    assert read_verdict(git_repo).gate.status.value == "in_progress"
    assert evaluate_gate(git_repo, COMMAND, runtime="codex").block
