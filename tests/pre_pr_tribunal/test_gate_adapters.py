from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from pre_pr_tribunal import (
    evidence_runtime,
    gate,
    hook_common,
    pr_override_grant,
    round_grant,
)
from pre_pr_tribunal.gate import GateCode, evaluate_gate
from pre_pr_tribunal.git_state import GitStateError, capture_snapshot
from pre_pr_tribunal.model import VERDICT_SCHEMA_VERSION, Reviewer, SchemaError
from pre_pr_tribunal.shell_scan import ScanKind, ScanResult
from pre_pr_tribunal.verdict_store import begin_round, finalize_round, read_verdict
from tests.pre_pr_tribunal.test_model_store import submit_reviewer_report


PACKAGE = Path(__file__).resolve().parents[2] / "hooks" / "pre_pr_tribunal"
MAX_PAYLOAD_BYTES = 1024 * 1024
COMMAND = "gh pr create"
BOUND_COMMAND = "PATH=/usr/bin:/bin /usr/bin/gh pr create --base master"
INHERITED_PATH_COMMAND = "/usr/bin/gh pr create --base master"


def _git(repo: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["/usr/bin/git", "-C", str(repo), *arguments],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return result.stdout.strip()


def _commit(repo: Path, text: str) -> None:
    target = repo / "tracked.txt"
    target.write_text(target.read_text(encoding="utf-8") + text, encoding="utf-8")
    _git(repo, "add", "tracked.txt")
    _git(repo, "commit", "-qm", text.strip())


def _execution(identifier: str) -> dict[str, object]:
    stdout = "1 passed"
    return {
        "id": identifier,
        "command": "printf '1 passed'",
        "exit_code": 0,
        "stdout_excerpt": stdout,
        "stderr_excerpt": "",
        "capture_sha256": hashlib.sha256(stdout.encode()).hexdigest(),
        "truncated": False,
    }


def _finding(identifier: str) -> dict[str, object]:
    reviewer = identifier[0]
    return {
        "id": identifier,
        "reviewer": reviewer,
        "severity": "HIGH",
        "title": "Incorrect boundary",
        "rationale": "The boundary permits an invalid state.",
        "path": "tracked.txt",
        "line": 1,
        "execution_ids": [],
        "acceptance_condition": "The invalid state is rejected.",
        "reversal_cost": "After merge, affected deployments require rollback.",
    }


def _write_json(path: Path, value: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)
    return path


def _override_digest(repo: Path, runtime: str = "codex") -> str:
    value = pr_override_grant.preview_grant_binding(repo, runtime=runtime)[
        "verdict_sha256"
    ]
    assert isinstance(value, str)
    return value


def _reports(
    repo: Path,
    snapshot,
    *,
    round_number: int = 1,
    finding_id: str | None = None,
    prior_response: dict[str, object] | None = None,
) -> dict[str, Path]:
    result = {}
    for reviewer in "ABC":
        value = {
            "schema": 1,
            "reviewer": reviewer,
            "round": round_number,
            "snapshot": {
                "head_sha": snapshot.head_sha,
                "diff_sha256": snapshot.diff_sha256,
            },
            "status": "complete",
            "findings": (
                [_finding(finding_id)]
                if finding_id is not None and finding_id.startswith(reviewer)
                else []
            ),
            "executions": [],
            "claims": [],
            "prior_decisions": (
                [prior_response]
                if prior_response is not None
                and prior_response["decision_id"].split("-")[2] == reviewer
                else []
            ),
        }
        if reviewer == "B":
            stdout = "1 passed"
            value.update({
                "executions": [{
                    "id": f"B-R{round_number}-E999",
                    "command": "printf '1 passed'",
                    "exit_code": 0,
                    "stdout_excerpt": stdout,
                    "stderr_excerpt": "",
                    "capture_sha256": hashlib.sha256(stdout.encode()).hexdigest(),
                    "truncated": False,
                }],
                "claims": [{
                    "id": f"B-R{round_number}-C999",
                    "statement": "The reviewed behavior is executable.",
                    "result": "supported",
                    "execution_ids": [f"B-R{round_number}-E999"],
                    "reason": "",
                }],
                "coverage": {"complete": True, "primary_entry_paths": []},
            })
        submit_reviewer_report(repo, reviewer=Reviewer(reviewer), raw=json.dumps(value).encode())
        result[reviewer] = repo / f".review/inbox/round-{round_number}/{reviewer}.json"
    return result


def _finish_round(
    repo: Path,
    *,
    round_number: int = 1,
    finding_id: str | None = None,
    prior_response: dict[str, object] | None = None,
):
    pending = begin_round(
        repo, base="master", runtime="codex", round_number=round_number
    )
    return finalize_round(
        repo,
        reviewer_paths=_reports(
            repo,
            pending.snapshot,
            round_number=round_number,
            finding_id=finding_id,
            prior_response=prior_response,
        ),
    )


def _passing_verdict(repo: Path):
    return _finish_round(repo)


@pytest.mark.parametrize("version", (1, 2, 3, 4, 5))
def test_gate_accepts_terminal_versions_and_v2_contract_drift_is_stale(git_repo, version):
    _passing_verdict(git_repo)
    path = git_repo / ".review/verdict.json"
    value = json.loads(path.read_bytes())
    assert value["schema"] == VERDICT_SCHEMA_VERSION == 5
    if version < 5:
        del value["policy"]
    if version < 4:
        del value['evidence_binding']
        del value['evidence_fallback_reason']
        del value['evidence_contract']
    if version == 1:
        value["schema"] = 1
        del value["contract"]
        del value["lifecycle_id"]
        value["reviewers"] = {key: slot["report"]
                              for key, slot in value["reviewers"].items()}
        _write_json(path, value)
    elif version == 2:
        value["schema"] = 2
        value["contract"]["verdict_schema"] = 2
        del value["lifecycle_id"]
        _write_json(path, value)
    elif version == 3:
        value['schema'] = 3
        value['contract'] = {'report_text': 2, 'diff_recipe': 1, 'verdict_schema': 3}
        for slot in value['reviewers'].values():
            slot['receipt']['report_contract_version'] = 2
        value['reviewers']['B']['report'].pop('coverage')
        _write_json(path, value)
    elif version == 4:
        value["schema"] = 4
        value["contract"]["verdict_schema"] = 4
        _write_json(path, value)
    expected = GateCode.VERDICT_STALE if version < 5 else GateCode.PASS
    assert evaluate_gate(git_repo, BOUND_COMMAND).code is expected
    if version == 5:
        value["contract"]["diff_recipe"] = 99
        _write_json(path, value)
        assert evaluate_gate(git_repo, BOUND_COMMAND).code is GateCode.VERDICT_STALE


@pytest.mark.parametrize("name", ("codex_hook.py", "claude_hook.py"))
@pytest.mark.parametrize("state", ("pass", "fail", "contract_drift"))
def test_hook_adapter_consumes_native_current_terminal_contract(installed_package, git_repo, name, state):
    terminal = _finish_round(git_repo, finding_id="A-R1-001" if state == "fail" else None)
    assert terminal.schema == VERDICT_SCHEMA_VERSION
    if state == "contract_drift":
        value = terminal.to_json()
        value["contract"]["diff_recipe"] = 99
        _write_json(git_repo / ".review/verdict.json", value)
    result = run_adapter(installed_package, name, payload(git_repo, BOUND_COMMAND), git_repo)
    assert result.returncode == 0 and result.stderr == ""
    if state == "pass":
        assert result.stdout == ""
    else:
        specific = json.loads(result.stdout)["hookSpecificOutput"]
        assert specific["permissionDecision"] == "deny"
        assert ("BLOCKERS_OPEN" if state == "fail" else "VERDICT_STALE") in specific["permissionDecisionReason"]


def _decision(round_number: int, finding_id: str) -> dict[str, object]:
    reviewer = finding_id[0]
    return {
        "id": f"D-R{round_number}-{reviewer}-001",
        "finding_ref": {
            "round": round_number,
            "id": finding_id,
            "reviewer": reviewer,
        },
        "disposition": "fixed",
        "rationale": "Covered by a new regression test.",
        "executions": [_execution(f"D-R{round_number}-E001")],
    }


def _authorize_next_round(
    repo: Path, round_number: int, decisions_path: Path,
    evidence_bundle_sha256: str | None = None,
) -> None:
    preview = round_grant.preview_grant_binding(
        repo, base="master", runtime="codex", round_number=round_number,
        decisions_path=decisions_path, evidence_bundle_sha256=evidence_bundle_sha256,
    )
    round_grant.record_grant(
        repo, base="master", runtime="codex", round_number=round_number,
        decisions_path=decisions_path, evidence_bundle_sha256=evidence_bundle_sha256,
        expected_verdict_sha256=preview["verdict_sha256"],
        expected_binding_sha256=preview["binding_sha256"],
        reason="Fresh test approval after prior result", channel="relayed",
    )


def _round_three_failure(repo: Path):
    first = _finish_round(repo, finding_id="A-R1-001")
    _commit(repo, "round two fix\n")
    decisions_one = _write_json(
        repo / ".review/inbox/round-1/decisions.json",
        [_decision(1, "A-R1-001")],
    )
    _authorize_next_round(repo, 2, decisions_one)
    second = begin_round(
        repo,
        base="master",
        runtime="codex",
        round_number=2,
        decisions_path=decisions_one,
    )
    second_response = {
        "decision_id": "D-R1-A-001",
        "outcome": "reissued",
        "replacement_finding_id": "A-R2-001",
    }
    finalize_round(
        repo,
        reviewer_paths=_reports(
            repo,
            second.snapshot,
            round_number=2,
            finding_id="A-R2-001",
            prior_response=second_response,
        ),
    )
    _commit(repo, "round three fix\n")
    decisions_two = _write_json(
        repo / ".review/inbox/round-2/decisions.json",
        [_decision(2, "A-R2-001")],
    )
    _authorize_next_round(repo, 3, decisions_two)
    third = begin_round(
        repo,
        base="master",
        runtime="codex",
        round_number=3,
        decisions_path=decisions_two,
    )
    third_response = {
        "decision_id": "D-R2-A-001",
        "outcome": "reissued",
        "replacement_finding_id": "A-R3-001",
    }
    terminal = finalize_round(
        repo,
        reviewer_paths=_reports(
            repo,
            third.snapshot,
            round_number=3,
            finding_id="A-R3-001",
            prior_response=third_response,
        ),
    )
    assert first.gate.blocking_count == terminal.gate.blocking_count == 1
    return terminal


def _inconclusive_round(repo: Path):
    pending = begin_round(
        repo, base="master", runtime="codex", round_number=1
    )
    for reviewer in "ABC":
        value = {
            "schema": 1,
            "reviewer": reviewer,
            "round": 1,
            "snapshot": {
                "head_sha": pending.head_sha,
                "diff_sha256": pending.diff_sha256,
            },
            "status": "complete",
            "findings": [],
            "executions": [],
            "claims": [],
            "prior_decisions": [],
        }
        if reviewer == "B":
            value.update(
                {
                    "claims": [
                        {
                            "id": "B-R1-C001",
                            "statement": "The primary PR path is executable.",
                            "result": "unverified",
                            "execution_ids": [],
                            "reason": "UNAVAILABLE: The required runtime was unavailable.",
                        }
                    ],
                    "coverage": {
                        "complete": True,
                        "primary_entry_paths": [],
                    },
                }
            )
        submit_reviewer_report(
            repo,
            reviewer=Reviewer(reviewer),
            raw=json.dumps(value).encode(),
        )
    terminal = finalize_round(repo)
    assert terminal.gate.status.value == "inconclusive"
    return terminal


def _evidence_bundle(repo: Path):
    from pre_pr_tribunal.evidence_environment import PYTHON_TRACKED_READ_PROGRAM

    captured = evidence_runtime.capture_evidence(
        repo,
        base="master",
        profile="python-v1",
        command_cwd=".",
        argv=[
            "python3",
            "-I",
            "-S",
            "-c",
            PYTHON_TRACKED_READ_PROGRAM,
            "tracked.txt",
        ],
        timeout_seconds=3,
    )
    return evidence_runtime.freeze_evidence(
        repo,
        base="master",
        receipt_sha256s=[captured["receipt_sha256"]],
    )


def _reused_execution(repo: Path, frozen, *, round_number: int):
    from pre_pr_tribunal.evidence_lifecycle import reusable_execution

    entry = evidence_runtime.verify_evidence(
        repo,
        bundle_sha256=frozen["bundle_sha256"],
        expected_binding=frozen["binding"],
    )["eligible"][0]
    return {
        "id": f"B-R{round_number}-E001",
        **reusable_execution(repo, frozen["bundle_sha256"], entry),
    }


def _evidence_reports(
    repo: Path,
    verdict,
    frozen,
    *,
    finding_id: str | None = None,
    prior_response: dict[str, object] | None = None,
    unverified: bool = False,
) -> None:
    execution = _reused_execution(
        repo, frozen, round_number=verdict.round
    )
    for reviewer in "ABC":
        value = {
            "schema": 1,
            "reviewer": reviewer,
            "round": verdict.round,
            "snapshot": {
                "head_sha": verdict.head_sha,
                "diff_sha256": verdict.diff_sha256,
            },
            "status": "complete",
            "findings": (
                [_finding(finding_id)]
                if finding_id is not None and finding_id.startswith(reviewer)
                else []
            ),
            "executions": [],
            "claims": [],
            "prior_decisions": (
                [prior_response]
                if prior_response is not None and reviewer == "A"
                else []
            ),
        }
        if reviewer == "B":
            claims = [{
                "id": f"B-R{verdict.round}-C001",
                "statement": "The reviewed behavior is executable.",
                "result": "supported",
                "execution_ids": [execution["id"]],
                "reason": "",
            }]
            if unverified:
                claims.append({
                    "id": f"B-R{verdict.round}-C002",
                    "statement": "A required runtime path remains unverified.",
                    "result": "unverified",
                    "execution_ids": [],
                    "reason": "UNAVAILABLE: The required runtime is unavailable.",
                })
            value.update({
                "executions": [execution],
                "claims": claims,
                "coverage": {
                    "complete": True,
                    "primary_entry_paths": [],
                },
            })
        submit_reviewer_report(
            repo,
            reviewer=Reviewer(reviewer),
            raw=json.dumps(value).encode(),
        )


def _round_three_reused_evidence_failure(repo: Path):
    frozen = _evidence_bundle(repo)
    verdict = begin_round(
        repo,
        base="master",
        runtime="codex",
        round_number=1,
        evidence_bundle_sha256=frozen["bundle_sha256"],
    )
    _evidence_reports(repo, verdict, frozen, finding_id="A-R1-001")
    assert finalize_round(repo).gate.status.value == "fail"

    for round_number in (2, 3):
        _commit(repo, f"round {round_number} evidence fix\n")
        decisions = _write_json(
            repo
            / f".review/inbox/round-{round_number - 1}/decisions.json",
            [_decision(round_number - 1, f"A-R{round_number - 1}-001")],
        )
        frozen = _evidence_bundle(repo)
        _authorize_next_round(
            repo, round_number, decisions,
            evidence_bundle_sha256=frozen["bundle_sha256"],
        )
        verdict = begin_round(
            repo,
            base="master",
            runtime="codex",
            round_number=round_number,
            decisions_path=decisions,
            evidence_bundle_sha256=frozen["bundle_sha256"],
        )
        _evidence_reports(
            repo,
            verdict,
            frozen,
            finding_id=f"A-R{round_number}-001",
            prior_response={
                "decision_id": f"D-R{round_number - 1}-A-001",
                "outcome": "reissued",
                "replacement_finding_id": f"A-R{round_number}-001",
            },
        )
        terminal = finalize_round(repo)
        assert terminal.gate.status.value == "fail"
    return terminal, frozen


def _inconclusive_reused_evidence(repo: Path):
    frozen = _evidence_bundle(repo)
    verdict = begin_round(
        repo,
        base="master",
        runtime="codex",
        round_number=1,
        evidence_bundle_sha256=frozen["bundle_sha256"],
    )
    _evidence_reports(repo, verdict, frozen, unverified=True)
    terminal = finalize_round(repo)
    assert terminal.gate.status.value == "inconclusive"
    return terminal, frozen


@pytest.mark.parametrize("terminal_kind", ("fail", "inconclusive"))
def test_terminal_override_revalidates_reused_evidence_before_consuming(
    git_repo, terminal_kind
):
    if terminal_kind == "fail":
        terminal, frozen = _round_three_reused_evidence_failure(git_repo)
    else:
        terminal, frozen = _inconclusive_reused_evidence(git_repo)
    pr_override_grant.record_grant(
        git_repo,
        runtime="codex",
        expected_verdict_sha256=_override_digest(git_repo),
        reason="user approved the terminal result",
        channel="relayed",
        now=lambda: "2026-09-29T00:00:00Z",
    )
    bundle_path = (
        git_repo
        / ".review/evidence/bundles"
        / f"{frozen['bundle_sha256']}.json"
    )
    bundle_path.unlink()

    decision = evaluate_gate(
        git_repo,
        BOUND_COMMAND,
        runtime="codex",
    )
    assert terminal.gate.status.value == terminal_kind
    assert decision.code is GateCode.VERDICT_INVALID
    assert (git_repo / ".review/pr-override-grant.json").exists()


@pytest.mark.parametrize(
    ("name", "runtime"),
    (("codex_hook.py", "codex"), ("claude_hook.py", "claude")),
)
def test_terminal_override_grant_allows_exactly_one_hook_call(
    installed_package, git_repo, name, runtime
):
    terminal = _round_three_failure(git_repo)
    assert evaluate_gate(git_repo, BOUND_COMMAND).code is GateCode.ROUND_LIMIT_EXHAUSTED

    recorded = pr_override_grant.record_grant(
        git_repo,
        runtime=runtime,
        expected_verdict_sha256=_override_digest(git_repo, runtime),
        reason="user approved this terminal verdict in the prompt",
        channel="relayed",
        now=lambda: "2026-09-29T00:00:00Z",
    )
    grant_path = git_repo / ".review/pr-override-grant.json"
    assert recorded["binding"]["verdict_sha256"]
    assert recorded["channel"] == "relayed"
    assert (grant_path.stat().st_mode & 0o777) == 0o600

    allowed = run_adapter(
        installed_package, name, payload(git_repo, BOUND_COMMAND), git_repo
    )
    assert allowed.returncode == 0 and allowed.stdout == "" and allowed.stderr == ""
    assert not grant_path.exists()

    denied = run_adapter(
        installed_package, name, payload(git_repo, BOUND_COMMAND), git_repo
    )
    assert denied.returncode == 0 and denied.stderr == ""
    specific = json.loads(denied.stdout)["hookSpecificOutput"]
    assert specific["permissionDecision"] == "deny"
    assert "ROUND_LIMIT_EXHAUSTED" in specific["permissionDecisionReason"]
    assert terminal.gate.blocking_count == 1


def test_override_grant_is_runtime_bound_and_unsafe_file_fails_closed(
    installed_package, git_repo
):
    _round_three_failure(git_repo)
    pr_override_grant.record_grant(
        git_repo,
        runtime="codex",
        expected_verdict_sha256=_override_digest(git_repo),
        reason="user approved in Codex",
        channel="relayed",
        now=lambda: "2026-09-29T00:00:00Z",
    )
    grant_path = git_repo / ".review/pr-override-grant.json"

    wrong_runtime = run_adapter(
        installed_package,
        "claude_hook.py",
        payload(git_repo, BOUND_COMMAND),
        git_repo,
    )
    assert "ROUND_LIMIT_EXHAUSTED" in wrong_runtime.stdout
    assert grant_path.exists()

    grant_path.chmod(0o644)
    unsafe = run_adapter(
        installed_package,
        "codex_hook.py",
        payload(git_repo, BOUND_COMMAND),
        git_repo,
    )
    assert "VERDICT_UNSAFE" in unsafe.stdout
    assert grant_path.exists()


def test_override_grant_cannot_be_recorded_for_an_early_round_failure(git_repo):
    _finish_round(git_repo, finding_id="A-R1-001")

    with pytest.raises(SchemaError, match="^PR_OVERRIDE_NOT_ELIGIBLE$"):
        pr_override_grant.record_grant(
            git_repo,
            runtime="codex",
            expected_verdict_sha256="0" * 64,
            reason="do not bypass an early blocker",
            channel="relayed",
            now=lambda: "2026-09-29T00:00:00Z",
        )


def test_override_grant_concurrent_consumers_cannot_both_win(git_repo):
    verdict = _round_three_failure(git_repo)
    pr_override_grant.record_grant(
        git_repo,
        runtime="codex",
        expected_verdict_sha256=_override_digest(git_repo),
        reason="one approved PR attempt",
        channel="relayed",
        now=lambda: "2026-09-29T00:00:00Z",
    )

    def consume():
        try:
            return pr_override_grant.consume_matching_grant(
                git_repo, verdict=verdict, runtime="codex"
            )
        except SchemaError as error:
            assert error.code == "STORE_LOCKED"
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _index: consume(), range(4)))

    assert results.count(True) == 1
    assert pr_override_grant.consume_matching_grant(
        git_repo, verdict=verdict, runtime="codex"
    ) is False


def test_inconclusive_verdict_accepts_one_prompt_relayed_override(
    installed_package, git_repo
):
    _inconclusive_round(git_repo)
    assert evaluate_gate(git_repo, BOUND_COMMAND).code is GateCode.VERIFICATION_INCOMPLETE
    pr_override_grant.record_grant(
        git_repo,
        runtime="codex",
        expected_verdict_sha256=_override_digest(git_repo),
        reason="user accepts the missing runtime evidence",
        channel="relayed",
        now=lambda: "2026-09-29T00:00:00Z",
    )

    result = run_adapter(
        installed_package,
        "codex_hook.py",
        payload(git_repo, BOUND_COMMAND),
        git_repo,
    )
    assert result.returncode == 0 and result.stdout == "" and result.stderr == ""
    assert not (git_repo / ".review/pr-override-grant.json").exists()


def test_override_grant_does_not_bypass_snapshot_drift(git_repo):
    _round_three_failure(git_repo)
    pr_override_grant.record_grant(
        git_repo,
        runtime="codex",
        expected_verdict_sha256=_override_digest(git_repo),
        reason="approved before the snapshot moved",
        channel="relayed",
        now=lambda: "2026-09-29T00:00:00Z",
    )
    _commit(git_repo, "changed after approval\n")

    decision = evaluate_gate(git_repo, BOUND_COMMAND, runtime="codex")
    assert decision.code is GateCode.VERDICT_STALE
    assert (git_repo / ".review/pr-override-grant.json").exists()


def test_malformed_override_grant_remains_denied(git_repo):
    _round_three_failure(git_repo)
    grant = git_repo / ".review/pr-override-grant.json"
    _write_json(grant, {})

    decision = evaluate_gate(git_repo, BOUND_COMMAND, runtime="codex")
    assert decision.code is GateCode.ROUND_LIMIT_EXHAUSTED
    assert grant.exists()


class _OverrideTty:
    def __init__(self, answer):
        self.answer = answer

    def isatty(self):
        return True

    def readline(self):
        return self.answer


class _ChangingOverrideTty(_OverrideTty):
    def __init__(self, answer, verdict_path: Path):
        super().__init__(answer)
        self.verdict_path = verdict_path

    def readline(self):
        self.verdict_path.write_bytes(self.verdict_path.read_bytes() + b"\n")
        return super().readline()


def test_override_grant_cli_direct_relayed_and_revoke(
    git_repo, monkeypatch, capsys
):
    from pre_pr_tribunal.cli import main

    _round_three_failure(git_repo)
    monkeypatch.chdir(git_repo)
    grant = git_repo / ".review/pr-override-grant.json"

    relayed = [
        "pr-override-grant",
        "--runtime",
        "codex",
        "--verdict-sha256",
        _override_digest(git_repo),
        "--reason",
        "approved in the prompt",
        "--relayed",
    ]
    assert main(relayed) == 0
    assert json.loads(capsys.readouterr().out)["channel"] == "relayed"
    assert (grant.stat().st_mode & 0o777) == 0o600

    assert main(["pr-override-grant", "--runtime", "codex", "--revoke"]) == 0
    assert json.loads(capsys.readouterr().out) == {"revoked": True}
    assert not grant.exists()

    monkeypatch.setattr(sys, "stdin", _OverrideTty("override\n"))
    direct = [
        "pr-override-grant",
        "--runtime",
        "codex",
        "--reason",
        "approved in the terminal",
    ]
    assert main(direct) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["channel"] == "tty"
    assert "one-shot PR override" in captured.err


def test_override_grant_rejects_verdict_bytes_changed_after_preview(
    git_repo, monkeypatch, capsys
):
    from pre_pr_tribunal.cli import main

    _round_three_failure(git_repo)
    monkeypatch.chdir(git_repo)
    assert main(["pr-override-preview", "--runtime", "codex"]) == 0
    binding = json.loads(capsys.readouterr().out)

    verdict_path = git_repo / ".review/verdict.json"
    verdict_path.write_bytes(verdict_path.read_bytes() + b"\n")
    assert main(
        [
            "pr-override-grant",
            "--runtime",
            "codex",
            "--verdict-sha256",
            binding["verdict_sha256"],
            "--reason",
            "approved before verdict bytes changed",
            "--relayed",
        ]
    ) == 1
    assert capsys.readouterr().err == (
        "PRE_PR_TRIBUNAL:PR_OVERRIDE_VERDICT_CHANGED\n"
    )
    assert not (git_repo / ".review/pr-override-grant.json").exists()


def test_direct_override_rejects_verdict_bytes_changed_while_prompt_waits(
    git_repo, monkeypatch, capsys
):
    from pre_pr_tribunal.cli import main

    _round_three_failure(git_repo)
    monkeypatch.chdir(git_repo)
    verdict_path = git_repo / ".review/verdict.json"
    monkeypatch.setattr(
        sys, "stdin", _ChangingOverrideTty("override\n", verdict_path)
    )
    assert main(
        [
            "pr-override-grant",
            "--runtime",
            "codex",
            "--reason",
            "approved before verdict bytes changed",
        ]
    ) == 1
    captured = capsys.readouterr()
    assert "verdict " in captured.err
    assert captured.err.endswith("PRE_PR_TRIBUNAL:PR_OVERRIDE_VERDICT_CHANGED\n")
    assert not (git_repo / ".review/pr-override-grant.json").exists()


def test_override_grant_cli_requires_terminal_or_relayed_channel(
    git_repo, monkeypatch, capsys
):
    from pre_pr_tribunal.cli import main

    _round_three_failure(git_repo)
    monkeypatch.chdir(git_repo)
    assert main(
        [
            "pr-override-grant",
            "--runtime",
            "codex",
            "--reason",
            "no terminal",
        ]
    ) == 1
    assert capsys.readouterr().err == (
        "PRE_PR_TRIBUNAL:PR_OVERRIDE_GRANT_TTY_REQUIRED\n"
    )
    assert not (git_repo / ".review/pr-override-grant.json").exists()


def _verdict_payload(repo: Path) -> dict[str, object]:
    return json.loads((repo / ".review/verdict.json").read_text(encoding="utf-8"))


def _replace_verdict(repo: Path, value: object) -> None:
    _write_json(repo / ".review/verdict.json", value)


def payload(
    repo: Path,
    command: object,
    *,
    camel: bool = False,
    tool: object = "Bash",
) -> dict[str, object]:
    if camel:
        return {
            "hookEventName": "PreToolUse",
            "toolName": tool,
            "cwd": str(repo),
            "toolInput": {"command": command},
        }
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "cwd": str(repo),
        "tool_input": {"command": command},
    }


@pytest.fixture
def installed_package(tmp_path: Path) -> Path:
    target = tmp_path / "installed" / "pre_pr_tribunal"
    shutil.copytree(PACKAGE, target)
    return target


def run_adapter(
    installed_package: Path,
    name: str,
    body: object,
    repo: Path,
) -> subprocess.CompletedProcess[str]:
    raw = body if isinstance(body, str) else json.dumps(body)
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.update(HOME=str(repo.parent), PYTHONNOUSERSITE="1")
    return subprocess.run(
        [sys.executable, str(installed_package / name)],
        input=raw,
        text=True,
        capture_output=True,
        check=False,
        cwd=repo,
        env=environment,
    )


def assert_decision(repo: Path, expected: GateCode) -> None:
    decision = evaluate_gate(repo, BOUND_COMMAND)
    assert decision.code is expected
    assert decision.block is (expected is not GateCode.PASS)


def test_scan_precedes_repository_and_verdict_work(git_repo: Path):
    outside = git_repo.parent / "not-a-repository"
    outside.mkdir()
    assert evaluate_gate(outside, "gh pr view").code is GateCode.NOT_PR_CREATE
    assert evaluate_gate(outside, "gh pr view").block is False
    ambiguous = evaluate_gate(outside, "gh pr create > # missing operand")
    assert ambiguous == (type(ambiguous))(True, GateCode.COMMAND_AMBIGUOUS)


@pytest.mark.parametrize(
    "command",
    [
        "exec -- gh pr create --draft",
        "exec -cl gh pr create --draft",
        "/usr/bin/time --format elapsed gh pr create --draft",
        "g$'\\150' pr create --draft",
        "gh $'--re\\160o=owner/repo' pr create --draft",
        "gh p$'r' create --draft",
    ],
)
def test_shell_forms_cannot_bypass_state_preflight(tmp_path: Path, command: str):
    decision = evaluate_gate(tmp_path, command)

    assert decision.block is True
    assert decision.code is not GateCode.NOT_PR_CREATE


def test_eval_candidate_cannot_bypass_state_preflight(tmp_path: Path):
    decision = evaluate_gate(
        tmp_path, "eval '/usr/bin/gh pr' create --base master"
    )

    assert decision == gate.GateDecision(True, GateCode.COMMAND_AMBIGUOUS)


@pytest.mark.parametrize(
    "command",
    (
        "bash -c $'g\\x68 pr create --base master'",
        'bash -c "gh pr create --base master $DYNAMIC"',
        "env -S 'gh pr create --base master'",
        "env --split-string='gh pr create --base master'",
    ),
)
def test_alternate_argv_cannot_bypass_state_preflight(tmp_path: Path, command: str):
    decision = evaluate_gate(tmp_path, command)

    assert decision.block is True
    assert decision.code is not GateCode.NOT_PR_CREATE


@pytest.mark.parametrize(
    "command",
    (
        "gh pr new --base master",
        "coproc gh pr create --base master",
        "coproc { gh pr create --base master; }",
        "coproc PR_JOB { gh pr create --base master; }",
    ),
)
def test_alias_and_coproc_forms_are_command_ambiguous(
    tmp_path: Path, command: str
):
    assert evaluate_gate(tmp_path, command) == gate.GateDecision(
        True, GateCode.COMMAND_AMBIGUOUS
    )


@pytest.mark.parametrize(
    "command",
    (
        "! PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
        "time PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
        "coproc PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
        "if true; then PATH=/usr/bin:/bin /usr/bin/gh pr create --base master; fi",
        "while false; do PATH=/usr/bin:/bin /usr/bin/gh pr create --base master; done",
        "until true; do PATH=/usr/bin:/bin /usr/bin/gh pr create --base master; done",
        "nohup /usr/bin/gh pr create --base master",
        "nice -n 1 /usr/bin/gh pr create --base master",
        "stdbuf -oL /usr/bin/gh pr create --base master",
        "setsid --fork /usr/bin/gh pr create --base master",
        "sudo -n /usr/bin/gh pr create --base master",
        "timeout 2 /usr/bin/gh pr create --base master",
        "taskset 0x1 /usr/bin/gh pr create --base master",
        "chrt --idle 0 /usr/bin/gh pr create --base master",
        "ionice --class 3 /usr/bin/gh pr create --base master",
        "builtin command /usr/bin/gh pr create --base master",
        "builtin exec /usr/bin/gh pr create --base master",
        "builtin builtin command /usr/bin/gh pr create --base master",
        "builtin -- builtin -- exec /usr/bin/gh pr create --base master",
        "taskset -ca 0 /usr/bin/gh pr create --base master",
        "taskset -ac 0 /usr/bin/gh pr create --base master",
        "taskset -c -a 0 /usr/bin/gh pr create --base master",
        "rtk /usr/bin/gh pr create --base master",
        "xargs -0 /usr/bin/gh pr create --base master",
        "bash script.sh /usr/bin/gh pr create --base master",
    ),
)
def test_control_and_execution_wrappers_are_command_ambiguous(
    tmp_path: Path, command: str
):
    assert evaluate_gate(tmp_path, command) == gate.GateDecision(
        True, GateCode.COMMAND_AMBIGUOUS
    )


@pytest.mark.parametrize(
    ("runtime", "tool"), [("claude", "Bash"), ("codex", "shell_command")]
)
def test_scanner_exception_denies_with_bounded_reason(
    runtime: str, tool: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    canary = "private-scanner-exception-canary"
    raw = json.dumps(
        payload(tmp_path, "gh --version", camel=runtime == "codex", tool=tool)
    ).encode()

    class Stdin:
        buffer = io.BytesIO(raw)

    def fail(_command: str):
        raise RuntimeError(canary)

    stdout = io.StringIO()
    stderr = io.StringIO()
    monkeypatch.setattr(hook_common.sys, "stdin", Stdin())
    monkeypatch.setattr(hook_common.sys, "stdout", stdout)
    monkeypatch.setattr(hook_common.sys, "stderr", stderr)
    monkeypatch.setattr(gate, "scan_pr_create", fail)

    assert hook_common.adapter_main(runtime) == 0
    assert stderr.getvalue() == ""
    output = stdout.getvalue()
    assert canary not in output
    decision = json.loads(output)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    reason = decision["permissionDecisionReason"]
    assert "[PRE-PR-TRIBUNAL:COMMAND_AMBIGUOUS:SCAN_FAILURE]" in reason


@pytest.mark.parametrize("failure", ("exception", "result"))
def test_cd_inner_scanner_failure_preserves_bounded_reason(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, failure: str
):
    command = f"cd {git_repo} && {BOUND_COMMAND}"
    real_scan = gate.scan_pr_create

    def fail_inner(candidate: str, *, expected_base: str | None = None):
        if candidate == BOUND_COMMAND and expected_base is None:
            if failure == "exception":
                raise RuntimeError("private-inner-scanner-error")
            return ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "SCAN_FAILURE")
        return real_scan(candidate, expected_base=expected_base)

    monkeypatch.setattr(gate, "scan_pr_create", fail_inner)

    decision = evaluate_gate(git_repo.parent, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS
    assert decision.reason == "SCAN_FAILURE"


@pytest.mark.parametrize("failure", ("exception", "result"))
def test_bound_scanner_failure_preserves_bounded_reason(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, failure: str
):
    _passing_verdict(git_repo)
    real_scan = gate.scan_pr_create

    def fail_bound(candidate: str, *, expected_base: str | None = None):
        if expected_base is not None:
            if failure == "exception":
                raise RuntimeError("private-bound-scanner-error")
            return ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "SCAN_FAILURE")
        return real_scan(candidate, expected_base=expected_base)

    monkeypatch.setattr(gate, "scan_pr_create", fail_bound)

    decision = evaluate_gate(git_repo, BOUND_COMMAND)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS
    assert decision.reason == "SCAN_FAILURE"


def test_missing_verdict_requires_tribunal(git_repo: Path):
    assert_decision(git_repo, GateCode.TRIBUNAL_REQUIRED)


@pytest.mark.parametrize(
    "unsafe", ("review_symlink", "verdict_symlink", "mode", "lock")
)
def test_unsafe_store_state_is_bounded(git_repo: Path, unsafe: str):
    held_lock = None
    if unsafe == "review_symlink":
        outside = git_repo.parent / "outside-review"
        outside.mkdir(mode=0o700)
        (git_repo / ".review").symlink_to(outside, target_is_directory=True)
        exclude = git_repo / ".git/info/exclude"
        exclude.write_text(exclude.read_text(encoding="utf-8") + "\n.review\n")
    else:
        _passing_verdict(git_repo)
        verdict = git_repo / ".review/verdict.json"
        if unsafe == "verdict_symlink":
            outside = _write_json(git_repo.parent / "outside.json", {})
            verdict.unlink()
            verdict.symlink_to(outside)
        elif unsafe == "mode":
            verdict.chmod(0o644)
        else:
            held_lock = os.open(git_repo / ".review/lock", os.O_RDWR)
            fcntl.flock(held_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert_decision(git_repo, GateCode.VERDICT_UNSAFE)
    finally:
        if held_lock is not None:
            os.close(held_lock)


@pytest.mark.parametrize(
    "raw",
    (
        "not json",
        '{"schema":1,"schema":1}',
        "[]",
        "{}",
        '{"schema":true}',
        '{"schema":"99"}',
        '{"schema":99.0}',
    ),
)
def test_malformed_or_non_strict_verdict_is_invalid(git_repo: Path, raw: str):
    _passing_verdict(git_repo)
    verdict = git_repo / ".review/verdict.json"
    verdict.write_text(raw, encoding="utf-8")
    verdict.chmod(0o600)
    assert_decision(git_repo, GateCode.VERDICT_INVALID)


def test_newer_integer_verdict_schema_is_distinct_and_stale(git_repo: Path):
    _passing_verdict(git_repo)
    verdict = git_repo / ".review/verdict.json"
    verdict.write_text('{"schema":99}', encoding="utf-8")
    verdict.chmod(0o600)

    with pytest.raises(SchemaError, match="VERDICT_SCHEMA_UNSUPPORTED"):
        read_verdict(git_repo)
    assert_decision(git_repo, GateCode.VERDICT_STALE)


def test_in_progress_review_is_incomplete(git_repo: Path):
    begin_round(git_repo, base="master", runtime="codex", round_number=1)
    assert_decision(git_repo, GateCode.REVIEW_INCOMPLETE)


def test_open_blocker_and_round_limit_are_distinct(git_repo: Path):
    _finish_round(git_repo, finding_id="A-R1-001")
    assert_decision(git_repo, GateCode.BLOCKERS_OPEN)


def test_round_three_failure_exhausts_the_gate(git_repo: Path):
    _round_three_failure(git_repo)
    assert_decision(git_repo, GateCode.ROUND_LIMIT_EXHAUSTED)


@pytest.mark.parametrize(
    ("mutation", "expected"),
    (
        ("repository", GateCode.VERDICT_STALE),
        ("head_ref", GateCode.VERDICT_STALE),
        ("base_sha", GateCode.VERDICT_STALE),
        ("merge_base", GateCode.VERDICT_STALE),
        ("digest", GateCode.VERDICT_STALE),
        ("round", GateCode.VERDICT_INVALID),
    ),
)
def test_persisted_binding_mutations_fail_closed(
    git_repo: Path, mutation: str, expected: GateCode
):
    _passing_verdict(git_repo)
    value = _verdict_payload(git_repo)
    if mutation == "repository":
        value["repository"] = "other/repository"
    elif mutation == "head_ref":
        value["head_ref"] = "refs/heads/alternate"
    elif mutation == "base_sha":
        value["base"]["sha"] = value["head_sha"]
    elif mutation == "merge_base":
        value["merge_base_sha"] = value["head_sha"]
    elif mutation == "digest":
        value["diff_sha256"] = "0" * 64
    else:
        value["round"] = 4
    _replace_verdict(git_repo, value)
    assert_decision(git_repo, expected)


def test_remote_base_move_is_stale(git_repo: Path):
    _passing_verdict(git_repo)
    _git(git_repo, "update-ref", "refs/remotes/origin/master", "HEAD")
    assert_decision(git_repo, GateCode.VERDICT_STALE)


def test_deleted_remote_base_ref_is_stale(git_repo: Path):
    _passing_verdict(git_repo)
    _git(git_repo, "update-ref", "-d", "refs/remotes/origin/master")
    assert_decision(git_repo, GateCode.VERDICT_STALE)


def test_malformed_stored_base_ref_is_invalid(git_repo: Path):
    _passing_verdict(git_repo)
    value = _verdict_payload(git_repo)
    value["base"]["ref"] = "bad..ref"
    _replace_verdict(git_repo, value)
    assert_decision(git_repo, GateCode.VERDICT_INVALID)


def test_head_move_is_stale(git_repo: Path):
    _passing_verdict(git_repo)
    _commit(git_repo, "head moved\n")
    assert_decision(git_repo, GateCode.VERDICT_STALE)


def test_symbolic_head_change_at_same_commit_is_stale(git_repo: Path):
    _passing_verdict(git_repo)
    _git(git_repo, "branch", "alternate")
    _git(git_repo, "checkout", "-q", "alternate")

    assert_decision(git_repo, GateCode.VERDICT_STALE)


def test_dirty_worktree_precedes_unsafe_verdict(git_repo: Path):
    _passing_verdict(git_repo)
    (git_repo / ".review/verdict.json").chmod(0o644)
    (git_repo / "dirty-canary.txt").write_text("dirty", encoding="utf-8")
    assert_decision(git_repo, GateCode.WORKTREE_DIRTY)


def test_strict_invalid_verdict_precedes_later_snapshot_drift(git_repo: Path):
    _passing_verdict(git_repo)
    _commit(git_repo, "head moved after verdict corruption\n")
    verdict = git_repo / ".review/verdict.json"
    verdict.write_text("not-json", encoding="utf-8")
    verdict.chmod(0o600)
    assert_decision(git_repo, GateCode.VERDICT_INVALID)


def test_snapshot_drift_precedes_schema_valid_in_progress_state(git_repo: Path):
    begin_round(git_repo, base="master", runtime="codex", round_number=1)
    _commit(git_repo, "head moved during review\n")
    assert_decision(git_repo, GateCode.VERDICT_STALE)


def test_exact_root_precedes_dirty_and_malformed_verdict(git_repo: Path):
    _passing_verdict(git_repo)
    nested = git_repo / ".review/nested"
    nested.mkdir()
    verdict = git_repo / ".review/verdict.json"
    verdict.write_text("not-json", encoding="utf-8")
    verdict.chmod(0o600)
    (git_repo / "dirty.txt").write_text("dirty", encoding="utf-8")
    assert_decision(nested, GateCode.REPOSITORY_UNSUPPORTED)


def test_subdirectory_non_github_and_non_git_roots_are_unsupported(
    git_repo: Path, tmp_path: Path
):
    _passing_verdict(git_repo)
    child = git_repo / "child"
    child.mkdir()
    assert_decision(child, GateCode.REPOSITORY_UNSUPPORTED)
    _git(git_repo, "remote", "set-url", "origin", "https://gitlab.com/o/r.git")
    assert_decision(git_repo, GateCode.REPOSITORY_UNSUPPORTED)
    outside = tmp_path / "outside"
    outside.mkdir()
    assert_decision(outside, GateCode.REPOSITORY_UNSUPPORTED)


def test_exact_current_terminal_pass_allows_runtime_policy(git_repo: Path):
    _passing_verdict(git_repo)
    assert evaluate_gate(git_repo, BOUND_COMMAND).code is GateCode.PASS
    assert evaluate_gate(git_repo, BOUND_COMMAND).block is False


def test_non_origin_gh_default_repository_cannot_reuse_pass(git_repo: Path):
    _passing_verdict(git_repo)
    _git(
        git_repo,
        "remote",
        "add",
        "other",
        "https://github.com/other/repository.git",
    )
    _git(git_repo, "config", "--local", "remote.other.gh-resolved", "base")

    assert_decision(git_repo, GateCode.REPOSITORY_UNSUPPORTED)


def test_worktree_gh_default_repository_cannot_reuse_pass(git_repo: Path):
    _passing_verdict(git_repo)
    _git(
        git_repo,
        "remote",
        "add",
        "other",
        "https://github.com/other/repository.git",
    )
    _git(git_repo, "config", "extensions.worktreeConfig", "true")
    _git(git_repo, "config", "--worktree", "remote.other.gh-resolved", "base")

    assert_decision(git_repo, GateCode.REPOSITORY_UNSUPPORTED)


def test_global_gh_default_repository_cannot_reuse_pass(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    isolated_home = tmp_path / "git-home"
    isolated_home.mkdir()
    monkeypatch.setenv("HOME", str(isolated_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(isolated_home / "xdg"))
    _passing_verdict(git_repo)
    _git(
        git_repo,
        "remote",
        "add",
        "other",
        "https://github.com/other/repository.git",
    )
    (isolated_home / ".gitconfig").write_text(
        '[remote "other"]\n\tgh-resolved = base\n', encoding="utf-8"
    )

    assert_decision(git_repo, GateCode.REPOSITORY_UNSUPPORTED)


def test_global_url_rewrite_cannot_reuse_pass(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    isolated_home = tmp_path / "git-home"
    isolated_home.mkdir()
    monkeypatch.setenv("HOME", str(isolated_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(isolated_home / "xdg"))
    _passing_verdict(git_repo)
    (isolated_home / ".gitconfig").write_text(
        '[url "https://github.com/other/repository.git"]\n'
        "\tinsteadOf = https://github.com/jhw7500/claude-config.git\n",
        encoding="utf-8",
    )

    assert_decision(git_repo, GateCode.REPOSITORY_UNSUPPORTED)


def test_origin_gh_default_repository_preserves_bound_pass(git_repo: Path):
    _git(git_repo, "config", "--local", "remote.origin.gh-resolved", "base")
    _passing_verdict(git_repo)

    assert_decision(git_repo, GateCode.PASS)


@pytest.mark.parametrize(
    "command",
    (
        'FOO="${VALUE@P}" gh pr create --base master',
        'env FOO="${VALUE@P}" gh pr create --base master',
    ),
)
def test_dynamic_leading_assignment_cannot_reuse_pass(
    git_repo: Path, command: str
):
    _passing_verdict(git_repo)

    assert evaluate_gate(git_repo, command) == gate.GateDecision(
        True, GateCode.COMMAND_AMBIGUOUS
    )


@pytest.mark.parametrize(
    "command",
    (
        COMMAND,
        "GH_REPO=other/repo gh pr create --base master",
        "env GH_HOST=github.example gh pr create --base master",
        "gh --repo other/repo pr create --base master",
        "gh pr create --base other",
        "gh pr create --base master --head other:branch",
    ),
)
def test_passing_verdict_rejects_unbound_target(git_repo: Path, command: str):
    _passing_verdict(git_repo)

    decision = evaluate_gate(git_repo, command)

    assert decision.block is True
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


def test_bound_target_override_reason_survives_gate_decision(git_repo: Path):
    _passing_verdict(git_repo)

    decision = evaluate_gate(git_repo, BOUND_COMMAND + " --head topic")

    assert decision.block is True
    assert decision.code is GateCode.COMMAND_AMBIGUOUS
    assert decision.reason == "TARGET_OVERRIDE"


@pytest.mark.parametrize(
    "command",
    (
        "gh pr create --base master --{head,head}=other",
        r"env -S 'gh\_pr\_create\_--base\_master'",
        "env G'H'_REPO=other/repo gh pr create --base master",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=url.other.insteadOf "
        "GIT_CONFIG_VALUE_0=origin gh pr create --base master",
        "bash -c 'gh pr create --base master'",
        'gh pr create --base master --title "${VALUE@P}"',
    ),
)
def test_passing_verdict_rejects_round_one_bypasses(git_repo: Path, command: str):
    _passing_verdict(git_repo)

    decision = evaluate_gate(git_repo, command)

    assert decision.block is True
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


@pytest.mark.parametrize(
    "command",
    (
        "env -vS 'gh pr create --base master'",
        "env -iv -S 'gh pr create --base master'",
        "env --unset OLD --debug --s='gh pr create --base master'",
        "env --split-str='gh pr create --base master'",
        "env -S 'gh' pr create --base master",
        "bash -O extglob -c 'gh pr create --base master'",
        "bash -o posix -c 'gh pr create --base master'",
        "gh pr --repo owner/repository create --base master",
    ),
)
def test_passing_verdict_rejects_round_two_bypasses(git_repo: Path, command: str):
    _passing_verdict(git_repo)

    decision = evaluate_gate(git_repo, command)

    assert decision.block is True
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


@pytest.mark.parametrize(
    "command",
    (
        "/tmp/gh pr create --base master",
        "PATH=/tmp gh pr create --base master",
        "LD_PRELOAD=/tmp/interpose.so /usr/bin/gh pr create --base master",
    ),
)
def test_passing_verdict_rejects_untrusted_gh_resolution(
    git_repo: Path, command: str
):
    _passing_verdict(git_repo)

    decision = evaluate_gate(git_repo, command)

    assert decision == gate.GateDecision(True, GateCode.COMMAND_AMBIGUOUS)


def test_passing_verdict_never_authorizes_mutable_bare_gh_lookup(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _passing_verdict(git_repo)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_gh = fake_bin / "gh"
    fake_gh.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_gh.unlink()
    fake_gh.symlink_to("/usr/bin/gh")
    monkeypatch.setenv("PATH", str(fake_bin))

    before = evaluate_gate(git_repo, "gh pr create --base master")
    replacement = fake_bin / "replacement"
    replacement.symlink_to("/usr/bin/false")
    replacement.replace(fake_gh)
    after = evaluate_gate(git_repo, "gh pr create --base master")

    denied = gate.GateDecision(True, GateCode.COMMAND_AMBIGUOUS)
    assert before == after == denied


def test_passing_verdict_never_authorizes_inherited_git_lookup(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _passing_verdict(git_repo)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "git").symlink_to("/usr/bin/false")
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")

    decision = evaluate_gate(git_repo, INHERITED_PATH_COMMAND)

    assert decision == gate.GateDecision(True, GateCode.COMMAND_AMBIGUOUS)


def test_command_local_system_path_overrides_inherited_git_lookup(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _passing_verdict(git_repo)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "git").symlink_to("/usr/bin/false")
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")

    decision = evaluate_gate(git_repo, BOUND_COMMAND)

    assert decision == gate.GateDecision(False, GateCode.PASS)


@pytest.mark.parametrize(
    "command",
    (
        "HOME=/tmp/alternate PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
        "XDG_CONFIG_HOME=/tmp/alternate PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
        "PATH+=:/tmp /usr/bin/gh pr create --base master",
        "PATH=/usr/bin:/bin PATH+=:/tmp /usr/bin/gh pr create --base master",
        "GIT_DIR+=suffix /usr/bin/gh pr create --base master",
    ),
)
def test_passing_verdict_rejects_noncanonical_leading_assignments(
    git_repo: Path, command: str
):
    _passing_verdict(git_repo)

    decision = evaluate_gate(git_repo, command)

    assert decision == gate.GateDecision(True, GateCode.COMMAND_AMBIGUOUS)


@pytest.mark.parametrize(
    "command",
    (
        'env -- "gh" pr create --base master',
        'command -p "gh" pr create --base master',
        r"env -S 'gh\cignored' pr create --base master",
        r"env --split-string='gh\cignored' pr create --base master",
    ),
)
def test_round_three_forms_cannot_bypass_state_preflight(
    tmp_path: Path, command: str
):
    decision = evaluate_gate(tmp_path, command)

    assert decision.block is True
    assert decision.code is not GateCode.NOT_PR_CREATE


@pytest.mark.parametrize(
    "name",
    (
        "GH_REPO",
        "GH_HOST",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0",
        "GIT_CONFIG_PARAMETERS",
        "GIT_SSH_COMMAND",
    ),
)
def test_passing_verdict_rejects_inherited_target_override(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, name: str
):
    _passing_verdict(git_repo)
    monkeypatch.setenv(name, "other")

    decision = evaluate_gate(git_repo, BOUND_COMMAND)

    assert decision.block is True
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


@pytest.mark.parametrize(
    ("name", "value"),
    (
        ("GH_HOST", "github.com"),
        ("GH_CONFIG_DIR", "/isolated/gh-config"),
        ("GIT_EDITOR", "true"),
        ("GIT_PAGER", "cat"),
        ("GIT_OPTIONAL_LOCKS", "0"),
        ("GIT_NO_REPLACE_OBJECTS", "1"),
    ),
)
def test_passing_verdict_allows_inherited_non_target_runtime_config(
    git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
):
    _passing_verdict(git_repo)
    monkeypatch.setenv(name, value)

    decision = evaluate_gate(git_repo, BOUND_COMMAND)

    assert decision.block is False
    assert decision.code is GateCode.PASS


@pytest.mark.parametrize("value", ("", "0", "true", "01"))
def test_gate_rejects_other_inherited_no_replace_objects_values(git_repo, monkeypatch, value):
    _passing_verdict(git_repo)
    monkeypatch.setenv("GIT_NO_REPLACE_OBJECTS", value)

    decision = evaluate_gate(git_repo, BOUND_COMMAND)

    assert decision.block is True
    assert decision.code is GateCode.COMMAND_AMBIGUOUS
    assert decision.reason == "TARGET_ENVIRONMENT"


@pytest.mark.parametrize("name", ("GIT_DIR", "GH_REPO"))
def test_gate_still_rejects_target_overrides_with_no_replace_objects(git_repo, monkeypatch, name):
    _passing_verdict(git_repo)
    monkeypatch.setenv("GIT_NO_REPLACE_OBJECTS", "1")
    monkeypatch.setenv(name, "other")

    decision = evaluate_gate(git_repo, BOUND_COMMAND)

    assert decision.block is True
    assert decision.code is GateCode.COMMAND_AMBIGUOUS
    assert decision.reason == "TARGET_ENVIRONMENT"


def test_no_replace_objects_refuses_snapshot_and_pr_with_replace_refs(git_repo, monkeypatch):
    _passing_verdict(git_repo)
    head = _git(git_repo, "rev-parse", "HEAD")
    head_tree = _git(git_repo, "rev-parse", "HEAD^{tree}")
    base_tree = _git(git_repo, "rev-parse", "HEAD^1^{tree}")
    assert head_tree != base_tree
    replacement = _git(git_repo, "commit-tree", base_tree, "-p", "HEAD^", "-m", "test replacement")
    _git(git_repo, "replace", head, replacement)
    monkeypatch.delenv("GIT_NO_REPLACE_OBJECTS", raising=False)
    assert _git(git_repo, "-c", "core.useReplaceRefs=true", "rev-parse", "HEAD^{tree}") == base_tree
    monkeypatch.setenv("GIT_NO_REPLACE_OBJECTS", "1")
    assert _git(git_repo, "-c", "core.useReplaceRefs=true", "rev-parse", "HEAD^{tree}") == head_tree

    with pytest.raises(GitStateError, match="^REPLACE_REFS_UNSUPPORTED$"):
        capture_snapshot(git_repo, "master")
    decision = evaluate_gate(git_repo, BOUND_COMMAND)

    assert decision.block is True
    assert decision.code is GateCode.REPOSITORY_UNSUPPORTED


@pytest.mark.parametrize("value", ("", "vim", "/tmp/editor-canary"))
def test_passing_verdict_rejects_untrusted_inherited_git_editor(
    git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
):
    _passing_verdict(git_repo)
    monkeypatch.setenv("GIT_EDITOR", value)

    decision = evaluate_gate(git_repo, BOUND_COMMAND)

    assert decision.block is True
    assert decision.code is GateCode.COMMAND_AMBIGUOUS
    assert decision.reason == "TARGET_ENVIRONMENT"


@pytest.mark.parametrize(
    ("name", "camel", "tool"),
    (
        ("claude_hook.py", False, "Bash"),
        ("claude_hook.py", True, "Bash"),
        ("codex_hook.py", True, "exec_command"),
        ("codex_hook.py", False, "Bash"),
        ("codex_hook.py", False, "shell"),
        ("codex_hook.py", True, "future_shell_tool"),
        ("codex_hook.py", False, "apply_patch"),
    ),
)
def test_missing_verdict_denies_supported_runtime_payloads_from_copied_package(
    installed_package: Path,
    name: str,
    camel: bool,
    tool: str,
    git_repo: Path,
):
    result = run_adapter(
        installed_package,
        name,
        payload(git_repo, COMMAND, camel=camel, tool=tool),
        git_repo,
    )
    decoded = json.loads(result.stdout)
    specific = decoded["hookSpecificOutput"]
    assert result.returncode == 0 and result.stderr == ""
    assert specific["hookEventName"] == "PreToolUse"
    assert specific["permissionDecision"] == "deny"
    assert "TRIBUNAL_REQUIRED" in specific["permissionDecisionReason"]
    assert result.stdout.endswith("\n")
    assert (
        result.stdout
        == json.dumps(decoded, ensure_ascii=False, separators=(",", ":")) + "\n"
    )


def test_claude_rejects_non_bash_but_codex_accepts_unfamiliar_command_tool(
    installed_package: Path, git_repo: Path
):
    body = payload(git_repo, COMMAND, tool="future_shell_tool")
    claude = run_adapter(installed_package, "claude_hook.py", body, git_repo)
    codex = run_adapter(installed_package, "codex_hook.py", body, git_repo)
    assert claude.returncode == codex.returncode == 0
    assert claude.stdout == claude.stderr == codex.stderr == ""
    assert "TRIBUNAL_REQUIRED" in codex.stdout


@pytest.mark.parametrize(
    ("camel", "patch"),
    (
        (
            False,
            "*** Begin Patch\n*** Update File: runner.sh\n@@\n"
            " run() {\n-    exit 0\n+    exit 7\n }\n*** End Patch",
        ),
        (
            True,
            "*** Begin Patch\n*** Add File: test_runner.py\n"
            "+def test_status():\n+    assert True\n*** End Patch\n",
        ),
    ),
    ids=("shell-update", "python-add"),
)
def test_codex_native_patch_is_not_a_shell_command(
    installed_package: Path, git_repo: Path, camel: bool, patch: str
):
    result = run_adapter(
        installed_package,
        "codex_hook.py",
        payload(git_repo, patch, camel=camel, tool="apply_patch"),
        git_repo,
    )
    assert result.returncode == 0
    assert result.stdout == result.stderr == ""


def test_unrelated_and_valid_pass_produce_no_output(
    installed_package: Path, git_repo: Path
):
    unrelated = run_adapter(
        installed_package,
        "codex_hook.py",
        payload(git_repo, "gh pr view", camel=True, tool="exec_command"),
        git_repo,
    )
    _passing_verdict(git_repo)
    allowed = run_adapter(
        installed_package,
        "claude_hook.py",
        payload(git_repo, BOUND_COMMAND),
        git_repo,
    )
    assert unrelated.returncode == allowed.returncode == 0
    assert unrelated.stdout == unrelated.stderr == ""
    assert allowed.stdout == allowed.stderr == ""


def test_ambiguous_command_denies_without_reading_state(
    installed_package: Path, git_repo: Path
):
    result = run_adapter(
        installed_package,
        "claude_hook.py",
        payload(git_repo, "gh pr create > # missing operand"),
        git_repo,
    )
    assert result.returncode == 0 and result.stderr == ""
    assert "COMMAND_AMBIGUOUS" in result.stdout
    assert "TRIBUNAL_REQUIRED" not in result.stdout


def test_adapter_reports_bounded_reason_without_reflecting_command(
    installed_package: Path, git_repo: Path
):
    _passing_verdict(git_repo)
    canary = "private-head-canary"
    command = BOUND_COMMAND + f" --head {canary}"

    result = run_adapter(
        installed_package,
        "codex_hook.py",
        payload(git_repo, command, camel=True, tool="exec_command"),
        git_repo,
    )

    decoded = json.loads(result.stdout)
    reason = decoded["hookSpecificOutput"]["permissionDecisionReason"]
    assert result.returncode == 0 and result.stderr == ""
    assert "[PRE-PR-TRIBUNAL:COMMAND_AMBIGUOUS:TARGET_OVERRIDE]" in reason
    assert "명령 형태" in reason
    assert "pre-pr-tribunal Skill을 다시 실행" not in reason
    assert canary not in reason


def test_deny_output_does_not_reflect_unbounded_reason():
    canary = "PRIVATE_REASON_CANARY_" + "X" * 80

    output = hook_common.deny_output(GateCode.COMMAND_AMBIGUOUS, canary)

    reason = output["hookSpecificOutput"]["permissionDecisionReason"]
    assert canary not in reason
    assert "[PRE-PR-TRIBUNAL:COMMAND_AMBIGUOUS]" in reason


def test_ambiguous_denial_tells_a_command_that_makes_no_pr_what_to_do():
    ambiguous, other = (
        hook_common.deny_output(code)["hookSpecificOutput"]["permissionDecisionReason"]
        for code in (GateCode.COMMAND_AMBIGUOUS, GateCode.TRIBUNAL_REQUIRED)
    )

    assert "PR을 만들려던 명령이 아니라면" in ambiguous
    assert "큰따옴표" in ambiguous and "파일로 받은 뒤" in ambiguous
    assert "PR을 만들려던 명령이 아니라면" not in other


@pytest.mark.parametrize(
    "body",
    (
        "not-json",
        "[]",
        '{"hook_event_name":"PreToolUse","hook_event_name":"PreToolUse"}',
        '{"hook_event_name":"PostToolUse","tool_name":"Bash","cwd":"/tmp",'
        '"tool_input":{"command":"gh pr create"}}',
        '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"/tmp",'
        '"tool_input":{}}',
    ),
)
@pytest.mark.parametrize("name", ("claude_hook.py", "codex_hook.py"))
def test_unreliable_payloads_are_unrelated_and_silent(
    installed_package: Path, name: str, body: str, git_repo: Path
):
    result = run_adapter(installed_package, name, body, git_repo)
    assert result.returncode == 0
    assert result.stdout == result.stderr == ""


@pytest.mark.parametrize("command", (None, 1, [], {}))
def test_non_string_command_is_unrelated(
    installed_package: Path, command: object, git_repo: Path
):
    result = run_adapter(
        installed_package,
        "codex_hook.py",
        payload(git_repo, command, camel=True, tool="unknown"),
        git_repo,
    )
    assert result.returncode == 0 and result.stdout == result.stderr == ""


@pytest.mark.parametrize("collision", ("event", "tool", "input"))
@pytest.mark.parametrize("name", ("claude_hook.py", "codex_hook.py"))
def test_alias_collisions_are_rejected_instead_of_preferred(
    installed_package: Path, name: str, collision: str, git_repo: Path
):
    body = payload(git_repo, COMMAND)
    if collision == "event":
        body["hookEventName"] = "PreToolUse"
    elif collision == "tool":
        body["toolName"] = "Bash"
    else:
        body["toolInput"] = {"command": COMMAND}
    result = run_adapter(installed_package, name, body, git_repo)
    assert result.returncode == 0 and result.stdout == result.stderr == ""


def test_payload_extra_keys_and_canaries_are_not_reflected(
    installed_package: Path, git_repo: Path
):
    secret = "ghp_payloadcanary123456"
    home = "/home/payload-canary/private"
    body = payload(git_repo, COMMAND, camel=True, tool="new-command-tool")
    body.update(unrelated={"secret": secret, "path": home})
    body["toolInput"]["extra"] = secret
    result = run_adapter(installed_package, "codex_hook.py", body, git_repo)
    assert "TRIBUNAL_REQUIRED" in result.stdout
    assert secret not in result.stdout and home not in result.stdout
    assert result.stderr == ""


def test_verdict_command_and_path_canaries_never_reach_deny_output(
    installed_package: Path, git_repo: Path
):
    _passing_verdict(git_repo)
    secret = "github_pat_verdict_canary_123456"
    absolute = "/home/verdict-canary/private"
    verdict = git_repo / ".review/verdict.json"
    verdict.write_text(f'{{"secret":"{secret}","path":"{absolute}"}}', encoding="utf-8")
    verdict.chmod(0o600)
    command = f"CANARY={secret} gh pr create --body {absolute}"
    result = run_adapter(
        installed_package,
        "claude_hook.py",
        payload(git_repo, command),
        git_repo,
    )
    assert "VERDICT_INVALID" in result.stdout
    assert secret not in result.stdout and absolute not in result.stdout
    assert str(git_repo) not in result.stdout and result.stderr == ""


def _payload_with_byte_size(repo: Path, size: int, marker: str = "") -> str:
    body = payload(repo, COMMAND)
    body["padding"] = marker
    raw = json.dumps(body, separators=(",", ":"))
    remaining = size - len(raw.encode())
    assert remaining >= 0
    body["padding"] = marker + "x" * remaining
    raw = json.dumps(body, separators=(",", ":"))
    assert len(raw.encode()) == size
    return raw


@pytest.mark.parametrize("name", ("claude_hook.py", "codex_hook.py"))
def test_payload_byte_boundary_fails_closed_above_limit(
    installed_package: Path, name: str, git_repo: Path
):
    canary = "payload_boundary_canary_123456"
    at_limit = run_adapter(
        installed_package,
        name,
        _payload_with_byte_size(git_repo, MAX_PAYLOAD_BYTES),
        git_repo,
    )
    over_limit = run_adapter(
        installed_package,
        name,
        _payload_with_byte_size(git_repo, MAX_PAYLOAD_BYTES + 1, canary),
        git_repo,
    )

    assert at_limit.returncode == over_limit.returncode == 0
    assert "TRIBUNAL_REQUIRED" in at_limit.stdout
    assert "COMMAND_AMBIGUOUS" in over_limit.stdout
    assert canary not in over_limit.stdout
    assert at_limit.stderr == over_limit.stderr == ""


@pytest.mark.parametrize("name", ("claude_hook.py", "codex_hook.py"))
def test_excessively_nested_payload_is_silent(
    installed_package: Path, name: str, git_repo: Path
):
    prefix = (
        '{"hook_event_name":"PreToolUse","tool_name":"Bash",'
        f'"cwd":{json.dumps(str(git_repo))},'
        '"tool_input":{"command":"gh pr create","nested":'
    )
    raw = prefix + "[" * 2000 + "0" + "]" * 2000 + "}}"
    result = run_adapter(installed_package, name, raw, git_repo)
    assert result.returncode == 0 and result.stdout == result.stderr == ""


def test_copied_cli_and_both_adapters_bootstrap_without_repository_pythonpath(
    installed_package: Path, git_repo: Path
):
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.update(HOME=str(git_repo.parent), PYTHONNOUSERSITE="1")
    cli = subprocess.run(
        [sys.executable, str(installed_package / "cli.py"), "--help"],
        cwd=git_repo,
        text=True,
        capture_output=True,
        check=False,
        env=environment,
    )
    assert cli.returncode == 2 and cli.stdout == ""
    assert cli.stderr == "PRE_PR_TRIBUNAL:USAGE\n"
    for name in ("claude_hook.py", "codex_hook.py"):
        result = run_adapter(
            installed_package, name, payload(git_repo, COMMAND), git_repo
        )
        assert result.returncode == 0 and result.stderr == ""
        assert "TRIBUNAL_REQUIRED" in result.stdout


def test_reliably_extracted_request_fails_closed_on_unexpected_evaluation_error(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
):
    canary = "ghp_unexpected_evaluation_canary_123456"
    raw = json.dumps(payload(git_repo, f"CANARY={canary} {COMMAND}")).encode()

    class Stdin:
        buffer = io.BytesIO(raw)

    stdout = io.StringIO()
    monkeypatch.setattr(hook_common.sys, "stdin", Stdin())
    monkeypatch.setattr(hook_common.sys, "stdout", stdout)
    monkeypatch.setattr(
        hook_common,
        "evaluate_gate",
        lambda _cwd, _command: (_ for _ in ()).throw(RuntimeError(canary)),
    )

    assert hook_common.adapter_main("claude") == 0
    assert "VERDICT_INVALID" in stdout.getvalue()
    assert canary not in stdout.getvalue()


def test_direct_gate_fails_closed_on_unexpected_core_error(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
):
    canary = "ghp_unexpected_core_canary_123456"
    monkeypatch.setattr(
        gate,
        "_exact_clean_root",
        lambda _cwd: (_ for _ in ()).throw(RuntimeError(canary)),
    )

    decision = evaluate_gate(git_repo, COMMAND)
    assert decision.block is True
    assert decision.code is GateCode.VERDICT_INVALID
