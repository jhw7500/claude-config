#!/usr/bin/python3
"""Bounded JSON-only command line interface for tribunal state."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import ctypes
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from pre_pr_tribunal.model import (  # type: ignore
        MAX_REPORT_BYTES,
        MIXED_SLOT_VERDICT_SCHEMAS,
        VERDICT_SCHEMA_VERSION,
        Reviewer,
        CaptureRecord,
        citable_excerpt,
        citable_tail_excerpt,
        report_command,
        TribunalError,
        validate_report_bytes,
    )
    from pre_pr_tribunal.git_state import (  # type: ignore
        capture_snapshot,
        capture_telemetry_candidate,
        check_telemetry_ignored,
    )
    from pre_pr_tribunal.review_context import (  # type: ignore
        reviewer_context_body,
        reviewer_context_envelope,
        snapshot_projection,
    )
    from pre_pr_tribunal.verdict_store import (  # type: ignore
        begin_round,
        finalize_round,
        migrate_legacy_pending_round,
        migrate_v2_pending_round,
        preview_policy,
        read_verdict,
        record_reviewer_failure,
        store_reviewer_report,
        submit_reviewer_report,
        validate_stored_reviewer_report,
    )
    from pre_pr_tribunal import telemetry, evidence_runtime, evidence_store, evidence_lifecycle  # type: ignore
    from pre_pr_tribunal import auto_run, intensity_grant, pr_override_grant, round_grant  # type: ignore
    from pre_pr_tribunal.policy import (  # type: ignore
        intensity_mode,
        validate_grant_lowering,
    )
else:
    from .model import (
        MAX_REPORT_BYTES,
        MIXED_SLOT_VERDICT_SCHEMAS,
        VERDICT_SCHEMA_VERSION,
        Reviewer,
        CaptureRecord,
        citable_excerpt,
        citable_tail_excerpt,
        report_command,
        TribunalError,
        validate_report_bytes,
    )
    from .git_state import (
        capture_snapshot, capture_telemetry_candidate, check_telemetry_ignored,
    )
    from .review_context import (
        reviewer_context_body, reviewer_context_envelope, snapshot_projection,
    )
    from .verdict_store import (
        begin_round,
        finalize_round,
        migrate_legacy_pending_round,
        migrate_v2_pending_round,
        preview_policy,
        read_verdict,
        record_reviewer_failure,
        store_reviewer_report,
        submit_reviewer_report,
        validate_stored_reviewer_report,
    )
    from . import telemetry, evidence_runtime, evidence_store, evidence_lifecycle
    from . import auto_run, intensity_grant, pr_override_grant, round_grant
    from .policy import intensity_mode, validate_grant_lowering


class _Parser(argparse.ArgumentParser):
    def parse_args(self, args=None, namespace=None):
        values = sys.argv[1:] if args is None else list(args)
        # Trailing unknown options are reported by the top-level parser, whose
        # prog does not contain the selected subcommand.
        self._evidence_command = bool(values and values[0].startswith('evidence-'))
        return super().parse_args(values, namespace)

    def error(self, message: str) -> None:
        if getattr(self, '_evidence_command', False) or 'evidence-' in self.prog:
            sys.stdout.write('{"reason_code":"EVIDENCE_USAGE"}\n')
            self.exit(2)
        self.exit(2, "PRE_PR_TRIBUNAL:USAGE\n")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(add_help=False)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser('evidence-capture', add_help=False)
    capture.add_argument('--base', required=True)
    capture.add_argument('--profile', required=True,
                         choices=('python-v1', 'node-lock-v1', 'node-sandbox-v1'))
    capture.add_argument('--cwd', required=True)
    capture.add_argument('--timeout', required=True, type=float)
    capture.add_argument('argv', nargs=argparse.REMAINDER)
    freeze = commands.add_parser('evidence-freeze', add_help=False)
    freeze.add_argument('--base', required=True)
    freeze.add_argument('--receipt', required=True, action='append')
    verify = commands.add_parser('evidence-verify', add_help=False)
    verify.add_argument('--bundle', required=True)
    verify.add_argument('--context', type=Path)
    verify.add_argument('--context-sha')
    project = commands.add_parser('evidence-project', add_help=False)
    project.add_argument('--reviewer-root', type=Path, required=True)
    begin = commands.add_parser("begin", add_help=False)
    begin.add_argument("--base", required=True)
    begin.add_argument("--runtime", required=True, choices=("claude", "codex"))
    begin.add_argument("--round", required=True, type=int, choices=(1, 2, 3))
    begin.add_argument("--decisions", type=Path)
    begin.add_argument('--evidence-bundle')
    begin.add_argument("--intensity", action="append")
    begin.add_argument("--intensity-requester", action="append")
    begin.add_argument("--intensity-reason", action="append")
    begin.add_argument("--auto-run")
    begin.add_argument("--expected-head")
    begin.add_argument("--fix-commit", action="append", default=[])
    auto_preview = commands.add_parser("auto-run-preview", add_help=False)
    auto_preview.add_argument("--base", required=True)
    auto_preview.add_argument("--runtime", required=True, choices=("claude", "codex"))
    auto_grant = commands.add_parser("auto-run-grant", add_help=False)
    auto_grant.add_argument("--base", required=True)
    auto_grant.add_argument("--runtime", required=True, choices=("claude", "codex"))
    auto_grant.add_argument("--binding-sha256", required=True)
    auto_grant.add_argument("--choice", required=True)
    auto_grant.add_argument("--reason", required=True)
    auto_grant.add_argument("--relayed", action="store_true")
    successor_preview = commands.add_parser("auto-run-successor-preview", add_help=False)
    successor_preview.add_argument("--auto-run", required=True)
    successor_preview.add_argument("--base", required=True)
    successor_preview.add_argument("--runtime", required=True, choices=("claude", "codex"))
    successor_grant = commands.add_parser("auto-run-successor-grant", add_help=False)
    successor_grant.add_argument("--auto-run", required=True)
    successor_grant.add_argument("--base", required=True)
    successor_grant.add_argument("--runtime", required=True, choices=("claude", "codex"))
    successor_grant.add_argument("--binding-sha256", required=True)
    successor_grant.add_argument("--choice", required=True)
    successor_grant.add_argument("--reason", required=True)
    successor_grant.add_argument("--relayed", action="store_true")
    auto_status = commands.add_parser("auto-run-status", add_help=False)
    auto_status.add_argument("--auto-run")
    auto_stop = commands.add_parser("auto-run-stop", add_help=False)
    auto_stop.add_argument("--auto-run", required=True)
    auto_stop.add_argument("--reason", required=True)
    preview = commands.add_parser("policy-preview", add_help=False)
    preview.add_argument("--base", required=True)
    preview.add_argument("--runtime", required=True, choices=("claude", "codex"))
    preview.add_argument("--intensity", action="append")
    preview.add_argument("--intensity-requester", action="append")
    preview.add_argument("--intensity-reason", action="append")
    grant = commands.add_parser("intensity-grant", add_help=False)
    grant.add_argument("--base", required=True)
    grant.add_argument("--runtime", required=True, choices=("claude", "codex"))
    grant.add_argument("--intensity")
    grant.add_argument("--reason")
    grant.add_argument("--relayed", action="store_true")
    grant.add_argument("--revoke", action="store_true")
    override = commands.add_parser("pr-override-grant", add_help=False)
    override.add_argument(
        "--runtime", required=True, choices=("claude", "codex")
    )
    override.add_argument("--reason")
    override.add_argument("--verdict-sha256")
    override.add_argument("--relayed", action="store_true")
    override.add_argument("--revoke", action="store_true")
    override_preview = commands.add_parser("pr-override-preview", add_help=False)
    override_preview.add_argument(
        "--runtime", required=True, choices=("claude", "codex")
    )
    re_review_preview = commands.add_parser("re-review-preview", add_help=False)
    re_review_preview.add_argument("--base", required=True)
    re_review_preview.add_argument("--runtime", required=True, choices=("claude", "codex"))
    re_review_preview.add_argument("--round", required=True, type=int, choices=(1, 2, 3))
    re_review_preview.add_argument("--decisions", type=Path)
    re_review_preview.add_argument("--evidence-bundle")
    re_review_preview.add_argument("--intensity", action="append")
    re_review_preview.add_argument("--intensity-requester", action="append")
    re_review_preview.add_argument("--intensity-reason", action="append")
    re_review_grant = commands.add_parser("re-review-grant", add_help=False)
    re_review_grant.add_argument("--base")
    re_review_grant.add_argument("--runtime", choices=("claude", "codex"))
    re_review_grant.add_argument("--round", type=int, choices=(1, 2, 3))
    re_review_grant.add_argument("--decisions", type=Path)
    re_review_grant.add_argument("--evidence-bundle")
    re_review_grant.add_argument("--intensity", action="append")
    re_review_grant.add_argument("--intensity-requester", action="append")
    re_review_grant.add_argument("--intensity-reason", action="append")
    re_review_grant.add_argument("--verdict-sha256")
    re_review_grant.add_argument("--binding-sha256")
    re_review_grant.add_argument("--reason")
    re_review_grant.add_argument("--relayed", action="store_true")
    re_review_grant.add_argument("--revoke", action="store_true")
    context = commands.add_parser("context", add_help=False)
    context.add_argument("--reviewer", required=True, choices=("A", "B", "C"))
    submit = commands.add_parser("submit-report", add_help=False)
    submit.add_argument("--reviewer", required=True, choices=("A", "B", "C"))
    # Telemetry-only flags stay untyped: a malformed value must not fail the
    # command at parse time, before stdin is read and the report is stored.
    submit.add_argument("--run-id")
    submit.add_argument("--attempt")
    # Reviewer B names the store its capture-run helper wrote.
    submit.add_argument("--captures", type=Path)
    capture = commands.add_parser("capture-run", add_help=False)
    capture.add_argument("--store", required=True, type=Path)
    capture.add_argument("--cwd", required=True, type=Path)
    capture.add_argument("--command", required=True, dest="shell_command")
    capture.add_argument("--timeout", type=int, default=100)
    response = commands.add_parser("reviewer-response", add_help=False)
    response.add_argument("--runtime", required=True, choices=("claude", "codex"))
    response.add_argument("--transcript", required=True, type=Path)
    response.add_argument("--thread-id")
    response.add_argument("--agent", required=True)
    response.add_argument("--output", required=True, type=Path)
    failure = commands.add_parser("record-failure", add_help=False)
    failure.add_argument("--reviewer", required=True, choices=("A", "B", "C"))
    failure.add_argument(
        "--reason",
        required=True,
        choices=("DISPATCH_FAILED", "REVIEWER_FAILED", "REVIEWER_TIMEOUT"),
    )
    commands.add_parser("migrate-legacy-pending", add_help=False)
    commands.add_parser("migrate-v2-pending", add_help=False)
    store = commands.add_parser("store-report", add_help=False)
    store.add_argument("--reviewer", required=True, choices=("A", "B", "C"))
    store.add_argument("--replace-pending-recovery", action="store_true")
    validate = commands.add_parser("validate-report", add_help=False)
    validate.add_argument("--reviewer", required=True, choices=("A", "B", "C"))
    validate.add_argument("--source", required=True, choices=("stdin", "stored"))
    finalize = commands.add_parser("finalize", add_help=False)
    finalize.add_argument("--reviewer-a", type=Path)
    finalize.add_argument("--reviewer-b", type=Path)
    finalize.add_argument("--reviewer-c", type=Path)
    commands.add_parser("status", add_help=False)
    start = commands.add_parser("telemetry-start", add_help=False)
    start.add_argument("--run-id", required=True)
    start.add_argument("--stage", required=True, choices=tuple(item.value for item in telemetry.TelemetryStage))
    start.add_argument("--reviewer", choices=("A", "B", "C"))
    start.add_argument("--attempt", required=True, type=int)
    for name in ("telemetry-finish", "telemetry-close"):
        terminal = commands.add_parser(name, add_help=False)
        terminal.add_argument("--run-id", required=True)
        if name == "telemetry-finish":
            terminal.add_argument("--span-id", required=True)
        terminal.add_argument("--outcome", required=True, choices=tuple(item.value for item in telemetry.TelemetryOutcome))
        terminal.add_argument("--reason-code")
    recover = commands.add_parser("telemetry-recover", add_help=False)
    recover.add_argument("--run-id", required=True)
    resume = commands.add_parser("telemetry-resume", add_help=False)
    resume.add_argument("--runtime", required=True, choices=("claude", "codex"))
    summary = commands.add_parser("telemetry-summary", add_help=False)
    summary.add_argument("--run-id")
    return parser


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _telemetry_unavailable(error: Exception) -> dict[str, str]:
    code = error.code if isinstance(error, TribunalError) else None
    if code not in {"TELEMETRY_INVALID", "TELEMETRY_FILE_UNSAFE", "TELEMETRY_TOO_LARGE", "TELEMETRY_CLOCK_ANOMALY"}:
        code = "TELEMETRY_INVALID"
    return {"status": "unavailable", "reason_code": code}


def _begin_with_telemetry(cwd, arguments, *, wall_clock=utc_now, monotonic_ns=time.monotonic_ns):
    run = span = None
    try:
        started_at, started_ns = wall_clock(), monotonic_ns()
        check_telemetry_ignored(cwd)
        run = telemetry.create_run(
            cwd, base_ref=arguments.base, runtime=arguments.runtime,
            round_number=arguments.round, started_at=started_at,
            started_monotonic_ns=started_ns,
        )
        # Start at entry clocks, including candidate lookup in the observed preflight.
        span = telemetry.start_span(
            cwd, run_id=run.run_id, stage=telemetry.TelemetryStage.SNAPSHOT_PREFLIGHT,
            reviewer=None, attempt=1, started_at=started_at, started_monotonic_ns=started_ns,
        )
        candidate = capture_telemetry_candidate(cwd)
        telemetry.record_candidate(cwd, run_id=run.run_id, repository=candidate.repository,
                                   head_ref=candidate.head_ref, head_sha=candidate.head_sha)
        projection = {"status": "active", "run_id": run.run_id}
    except Exception as error:
        projection = _telemetry_unavailable(error)

    # Keep the primary transaction outside every telemetry exception handler.
    try:
        verdict = begin_round(
            cwd, base=arguments.base, runtime=arguments.runtime,
            round_number=arguments.round, decisions_path=arguments.decisions,
            evidence_bundle_sha256=getattr(arguments, 'evidence_bundle', None),
            intensity_values=getattr(arguments, "intensity", None),
            intensity_requester=getattr(arguments, "intensity_requester", None),
            intensity_reason=getattr(arguments, "intensity_reason", None),
            auto_run_id=getattr(arguments, "auto_run", None),
            expected_head=getattr(arguments, "expected_head", None),
            fix_commits=getattr(arguments, "fix_commit", ()),
        )
    except TribunalError as primary_error:
        try:
            if run is not None:
                ended_at, ended_ns = wall_clock(), monotonic_ns()
                if span is not None:
                    telemetry.finish_span(
                        cwd, run_id=run.run_id, span_id=span.span_id,
                        outcome=telemetry.TelemetryOutcome.FAILURE, reason_code=primary_error.code,
                        ended_at=ended_at, ended_monotonic_ns=ended_ns,
                    )
                telemetry.close_run(cwd, run_id=run.run_id,
                    outcome=telemetry.TelemetryOutcome.FAILURE, reason_code=primary_error.code,
                    ended_at=ended_at, ended_monotonic_ns=ended_ns)
        except Exception:
            pass
        raise
    try:
        if run is not None:
            telemetry.bind_run(cwd, run_id=run.run_id, snapshot=verdict.snapshot,
                               lifecycle_id=verdict.lifecycle_id)
            if span is not None:
                telemetry.finish_span(
                    cwd, run_id=run.run_id, span_id=span.span_id,
                    outcome=telemetry.TelemetryOutcome.SUCCESS, reason_code=None,
                    ended_at=wall_clock(), ended_monotonic_ns=monotonic_ns(),
                )
    except Exception as error:
        projection = _telemetry_unavailable(error)
    return verdict, projection


def _submit_with_telemetry(
    cwd, arguments, raw, *, captures=None, wall_clock=utc_now, monotonic_ns=time.monotonic_ns,
):
    """Own the report_store span when the caller supplies its run and request ordinal."""
    reviewer = Reviewer(arguments.reviewer)
    run_id, attempt = arguments.run_id, arguments.attempt
    span = None
    if run_id is not None and attempt is not None:
        try:
            check_telemetry_ignored(cwd)
            span = telemetry.start_span(
                cwd, run_id=run_id, stage=telemetry.TelemetryStage.REPORT_STORE,
                reviewer=reviewer, attempt=int(attempt),
                started_at=wall_clock(), started_monotonic_ns=monotonic_ns(),
            )
        except Exception:
            span = None

    # The review lock is exclusive and non-reentrant, so every telemetry call
    # sits strictly before or after the primary transaction, never around it.
    try:
        receipt = submit_reviewer_report(cwd, reviewer=reviewer, raw=raw, captures=captures)
    except Exception as primary_error:
        try:
            if span is not None:
                telemetry.finish_span(
                    cwd, run_id=run_id, span_id=span.span_id,
                    outcome=telemetry.TelemetryOutcome.FAILURE,
                    reason_code=primary_error.code if isinstance(primary_error, TribunalError) else None,
                    ended_at=wall_clock(), ended_monotonic_ns=monotonic_ns(),
                )
        except Exception:
            pass
        raise
    try:
        if span is not None:
            telemetry.finish_span(
                cwd, run_id=run_id, span_id=span.span_id,
                outcome=telemetry.TelemetryOutcome.SUCCESS, reason_code=None,
                ended_at=wall_clock(), ended_monotonic_ns=monotonic_ns(),
            )
    except Exception:
        pass
    return receipt


def _telemetry_command(cwd, arguments, *, wall_clock=utc_now, monotonic_ns=time.monotonic_ns):
    try:
        check_telemetry_ignored(cwd)
        if arguments.command == "telemetry-resume":
            run = telemetry.resume_run(cwd, runtime=arguments.runtime,
                                       started_at=wall_clock(), started_monotonic_ns=monotonic_ns())
            return {"status": "active", "run_id": run.run_id}
        run_id = arguments.run_id
        if arguments.command == "telemetry-summary":
            return telemetry.summarize_run(cwd, run_id=run_id)
        if arguments.command == "telemetry-start":
            span = telemetry.start_span(
                cwd, run_id=run_id, stage=telemetry.TelemetryStage(arguments.stage),
                reviewer=Reviewer(arguments.reviewer) if arguments.reviewer else None,
                attempt=arguments.attempt, started_at=wall_clock(), started_monotonic_ns=monotonic_ns(),
            )
            return {"run_id": run_id, "span_id": span.span_id, "stage": span.stage.value,
                    "reviewer": span.reviewer.value if span.reviewer else None, "status": "running"}
        if arguments.command == "telemetry-finish":
            span = telemetry.finish_span(
                cwd, run_id=run_id, span_id=arguments.span_id,
                outcome=telemetry.TelemetryOutcome(arguments.outcome), reason_code=arguments.reason_code,
                ended_at=wall_clock(), ended_monotonic_ns=monotonic_ns(),
            )
            return {"run_id": run_id, "span_id": span.span_id,
                    "status": span.outcome.value, "duration_ms": span.duration_ms}
        if arguments.command == "telemetry-recover":
            recovered = telemetry.recover_run(cwd, run_id=run_id,
                ended_at=wall_clock(), ended_monotonic_ns=monotonic_ns())
            return {"run_id": run_id, "recovered_count": recovered}
        run = telemetry.close_run(cwd, run_id=run_id,
            outcome=telemetry.TelemetryOutcome(arguments.outcome), reason_code=arguments.reason_code,
            ended_at=wall_clock(), ended_monotonic_ns=monotonic_ns())
        return {"run_id": run_id, "status": run.outcome.value}
    except Exception as error:
        raise TribunalError(_telemetry_unavailable(error)["reason_code"]) from None


def _status(verdict) -> dict[str, object]:
    payload: dict[str, object] = {
        "round": verdict.round,
        "gate_status": verdict.gate.status.value,
        "blocking_count": verdict.gate.blocking_count,
        "verdict_path": ".review/verdict.json",
        "verdict_schema": verdict.schema,
    }
    if verdict.schema in MIXED_SLOT_VERDICT_SCHEMAS:
        reviewers = {}
        for key in "ABC":
            slot = verdict.reviewers[key]
            projected = {
                "state": slot.status,
                "attempt_count": slot.attempt_count,
                "last_error": slot.last_error,
            }
            if slot.status == "sealed":
                receipt = slot.receipt
                if receipt is None:
                    raise TribunalError("VERDICT_INVALID")
                projected.update(
                    raw_sha256=receipt.raw_sha256,
                    context_sha256=receipt.context_sha256,
                    report_contract_version=receipt.report_contract_version,
                    provenance=receipt.provenance,
                )
            reviewers[key] = projected
        payload["reviewers"] = reviewers
    if verdict.schema == VERDICT_SCHEMA_VERSION:
        if verdict.policy is None:
            raise TribunalError("POLICY_INVALID")
        payload["policy"] = verdict.policy.to_json()
        payload["active_reviewers"] = list(verdict.policy.active_reviewers)
        payload["pr_appendix"] = _pr_appendix(verdict)
    return payload


def _pr_appendix(verdict) -> str:
    header = ["**Pre-PR tribunal advisory findings**", ""]
    advisory_lines = []
    for key in verdict.policy.active_reviewers:
        report = verdict.reviewers[key].report
        if report is None:
            continue
        for finding in report.findings:
            if finding.severity.value not in {"MEDIUM", "LOW"}:
                continue
            location = finding.path + (
                f":{finding.line}" if finding.line is not None else ""
            )
            advisory_lines.append(
                f"- [{finding.severity.value}] {_markdown_text(finding.title)} "
                f"({_markdown_text(location)}, reviewer {key})"
            )
    if not advisory_lines:
        return ""
    maximum = 32 * 1024
    rendered = "\n".join((*header, *advisory_lines)) + "\n"
    if len(rendered.encode("utf-8")) <= maximum:
        return rendered

    marker = "- Additional advisory findings were omitted to keep this appendix within 32 KiB."
    bounded = list(header)
    for line in advisory_lines:
        candidate = "\n".join((*bounded, line, marker)) + "\n"
        if len(candidate.encode("utf-8")) <= maximum:
            bounded.append(line)
    return "\n".join((*bounded, marker)) + "\n"


def _markdown_text(value: str) -> str:
    escaped = []
    for character in value:
        if character in "\r\n\t  ":
            escaped.append(" ")
        elif character in "\\`*_{}[]<>()#+-.!|>":
            escaped.append("\\" + character)
        else:
            escaped.append(character)
    return "".join(escaped)


_DIAGNOSTIC_PATH = re.compile(r"(?:findings|executions)\[[0-9]{1,3}\](?:\.[a-z_][a-z0-9_]*){0,2}")
_MAX_REJECTION_STDERR_BYTES = 128


def _retry_detail(arguments, error: TribunalError, first_line: str) -> str:
    """Return the bounded second stderr line naming the reviewer and field, or nothing."""

    path = getattr(error, "path", None)
    if (
        arguments.command != "submit-report"
        or getattr(error, "from_submission", False) is not True
        or not isinstance(path, str)
        or _DIAGNOSTIC_PATH.fullmatch(path) is None
    ):
        return ""
    detail = f"PRE_PR_TRIBUNAL_DETAIL:reviewer={arguments.reviewer} path={path}\n"
    if len((first_line + detail).encode("ascii")) >= _MAX_REJECTION_STDERR_BYTES:
        return ""
    return detail


def _report_stdin() -> bytes:
    return sys.stdin.buffer.read(MAX_REPORT_BYTES + 1)


_AGENT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# The largest local transcripts, Codex controller rollouts, reach about 270 MB
# with single records up to about 20 MB. Reading stops at these bounds.
_MAX_TRANSCRIPT_BYTES = 1024 * 1024 * 1024
_MAX_TRANSCRIPT_LINE_BYTES = 64 * 1024 * 1024


def _transcript_records(transcript: Path, *, keep=None, wait_for_last_line=True):
    """Yield each JSONL object of a current-user regular transcript, reading at most the bound.

    A partial last line means the file is still being written: `RESPONSE_PENDING`
    after every complete line has parsed, or the end of the records without
    `wait_for_last_line`. `keep(number, line)` chooses the lines to parse; every
    line counts toward the bounds. Any other defect is `RESPONSE_INVALID`.
    """

    try:
        descriptor = os.open(transcript, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        raise TribunalError("RESPONSE_INVALID") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise TribunalError("RESPONSE_INVALID")
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            consumed = 0
            number = -1
            while True:
                number += 1
                line = handle.readline(min(_MAX_TRANSCRIPT_BYTES + 1 - consumed, _MAX_TRANSCRIPT_LINE_BYTES + 1))
                if not line:
                    return
                consumed += len(line)
                if consumed > _MAX_TRANSCRIPT_BYTES or len(line) > _MAX_TRANSCRIPT_LINE_BYTES:
                    raise TribunalError("RESPONSE_INVALID")
                if not line.endswith(b"\n"):
                    if not wait_for_last_line:
                        return
                    raise TribunalError("RESPONSE_PENDING")
                if not line.strip() or (keep is not None and not keep(number, line)):
                    continue
                try:
                    record = json.loads(line.decode("utf-8"))
                except (ValueError, RecursionError):
                    raise TribunalError("RESPONSE_INVALID") from None
                if not isinstance(record, dict):
                    raise TribunalError("RESPONSE_INVALID")
                yield record
    except OSError:
        raise TribunalError("RESPONSE_INVALID") from None
    finally:
        os.close(descriptor)


def _claude_reply(transcript: Path, agent: str) -> bytes:
    """Return the exact text of a Claude subagent's first reply to the controller's latest request.

    `RESPONSE_PENDING` means the reply is not recorded yet. Any other failure
    means the transcript cannot identify exactly one reply from this agent.
    """

    if _AGENT_ID.fullmatch(agent) is None:
        raise TribunalError("RESPONSE_INVALID")
    records = []
    for record in _transcript_records(transcript):
        if record.get("agentId") != agent:
            raise TribunalError("RESPONSE_INVALID")
        records.append(record)

    def message(record: dict) -> dict:
        value = record.get("message")
        return value if isinstance(value, dict) else {}

    def blocks(record: dict) -> list:
        content = message(record).get("content")
        return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []

    def is_request(record: dict) -> bool:
        # The controller's own prompts: the first one and its follow-ups. A meta
        # prompt from anything else, such as a finished background task, reopens
        # a stopped reviewer without asking for a new reply.
        attachment = record.get("attachment")
        if record.get("type") == "attachment" and isinstance(attachment, dict):
            # A follow-up that reaches a running reviewer is queued into its turn.
            origin = attachment.get("origin")
            return (
                attachment.get("type") == "queued_command"
                and isinstance(origin, dict)
                and origin.get("kind") == "coordinator"
            )
        if record.get("type") != "user":
            return False
        if not isinstance(message(record).get("content"), str) and any(
            block.get("type") == "tool_result" for block in blocks(record)
        ):
            return False
        origin = record.get("origin")
        return not record.get("isMeta") or (isinstance(origin, dict) and origin.get("kind") == "coordinator")

    start = 1 + max((index for index, record in enumerate(records) if is_request(record)), default=-1)
    tail = records[start:]

    def is_subagent_stop(record: dict) -> bool:
        attachment = record.get("attachment")
        return isinstance(attachment, dict) and attachment.get("hookEvent") == "SubagentStop"

    def is_stop(position: int) -> bool:
        # A stop is an assistant record no assistant record continues. Some
        # Claude Code versions leave stop_reason null on a delivered final
        # record; the SubagentStop hook record still marks that it stopped.
        record = tail[position]
        if record.get("type") != "assistant":
            return False
        stop_recorded = False
        for later in tail[position + 1:]:
            if later.get("type") == "assistant":
                return False
            if later.get("type") == "user":
                break
            if is_subagent_stop(later):
                stop_recorded = True
        reason = message(record).get("stop_reason")
        return reason == "end_turn" or (reason is None and stop_recorded)

    def reply_blocks(record: dict) -> list[dict]:
        reply_id = message(record).get("id")
        if not isinstance(reply_id, str):
            raise TribunalError("RESPONSE_INVALID")
        reply = []
        for sibling in tail:
            if sibling.get("type") != "assistant" or message(sibling).get("id") != reply_id:
                continue
            # A dropped item could have been another reply block.
            content = message(sibling).get("content")
            if not (isinstance(content, list) and content and all(isinstance(block, dict) for block in content)):
                raise TribunalError("RESPONSE_INVALID")
            reply.extend(content)
        return reply

    def handback_reply(position: int, call: dict) -> str:
        record = tail[position]
        response = message(record)
        if response.get("stop_reason") != "tool_use" or response.get("content") != [call]:
            raise TribunalError("RESPONSE_INVALID")
        if any(
            block is not call and block.get("type") not in ("thinking", "redacted_thinking")
            for block in reply_blocks(record)
        ):
            raise TribunalError("RESPONSE_INVALID")
        call_id = call.get("id")
        inputs = call.get("input")
        answer = inputs.get("message") if isinstance(inputs, dict) else None
        if not isinstance(call_id, str) or not call_id or not isinstance(answer, str):
            raise TribunalError("RESPONSE_INVALID")

        # The matching result acknowledges the call while the stop hook
        # confirms delivery. A new user message can reopen a stopped reviewer.
        delivered = False
        stopped = False
        for later in tail[position + 1:]:
            if later.get("type") == "assistant":
                raise TribunalError("RESPONSE_INVALID")
            if later.get("type") != "user":
                if delivered and is_subagent_stop(later):
                    stopped = True
                continue
            results = [
                block for block in blocks(later)
                if block.get("type") == "tool_result" and block.get("tool_use_id") == call_id
            ]
            if not results:
                break
            if (
                delivered or len(results) != 1 or message(later).get("content") != results
                or results[0].get("is_error", False) is not False
            ):
                raise TribunalError("RESPONSE_INVALID")
            delivered = True
        if not stopped:
            raise TribunalError("RESPONSE_PENDING")
        return answer

    # Select the first delivered reply to the latest request in transcript order.
    for position, record in enumerate(tail):
        if record.get("type") != "assistant":
            continue
        handback = next(
            (block for block in blocks(record)
             if block.get("type") == "tool_use" and block.get("name") == "SubagentHandback"),
            None,
        )
        if handback is not None:
            answer = handback_reply(position, handback)
            break
        if is_stop(position):
            texts = [block.get("text") for block in reply_blocks(record) if block.get("type") == "text"]
            # submit-report handles an empty reply as a retryable format error.
            if not texts:
                return b""
            if len(texts) != 1 or not isinstance(texts[0], str):
                raise TribunalError("RESPONSE_INVALID")
            answer = texts[0]
            break
    else:
        raise TribunalError("RESPONSE_PENDING")
    try:
        return answer.encode("utf-8")
    except UnicodeEncodeError:
        raise TribunalError("RESPONSE_INVALID") from None


_CAPTURE_RECORD = re.compile(r"capture-[0-9a-f]{32}\.json")
_CAPTURE_STREAM_BYTES = 1024 * 1024
# The helper kills a command soon after its captured output passes this.
_CAPTURE_OUTPUT_BYTES = 64 * 1024 * 1024
_PR_SET_CHILD_SUBREAPER = 36
# JSON escapes a control byte as six characters, so two capped streams fit with room.
_CAPTURE_RECORD_BYTES = 16 * 1024 * 1024
_CAPTURE_TIMEOUT_SECONDS = 480
_CAPTURE_RECORDS = 512
_CAPTURE_EXCERPT_CHARACTERS = 2000
_CAPTURE_COMMAND_BYTES = 4096


def _capture_store(store: Path) -> int:
    """Open a current-user, owner-only capture directory without following a link."""

    if not store.is_absolute():
        raise TribunalError("CAPTURE_STORE_UNSAFE")
    try:
        descriptor = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise TribunalError("CAPTURE_STORE_UNSAFE") from None
    info = os.fstat(descriptor)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        os.close(descriptor)
        raise TribunalError("CAPTURE_STORE_UNSAFE")
    return descriptor


def _capture_head(cwd: Path) -> str | None:
    result = subprocess.run(
        ["/usr/bin/git", "-C", str(cwd), "rev-parse", "--verify", "HEAD^{commit}"],
        stdin=subprocess.DEVNULL, capture_output=True, check=False,
    )
    head = result.stdout.decode("ascii", "replace").strip()
    return head if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", head) else None


def _become_subreaper() -> None:
    """Adopt the command's orphans so this helper can reap them; a no-op where unsupported."""
    try:
        ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    except (OSError, AttributeError):
        pass


def _reap_children() -> None:
    """Reap every exited child, waiting briefly for killed ones to finish dying."""
    deadline = time.monotonic() + 2
    while True:
        try:
            pid, _status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            if time.monotonic() >= deadline:
                return
            time.sleep(0.01)


def _kill_session(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        pass


def _read_capture(handle, digest) -> tuple[bytes, int]:
    """Feed a whole captured stream to `digest`; return its first bytes and its size."""
    handle.seek(0)
    head, size = bytearray(), 0
    while chunk := handle.read(1024 * 1024):
        digest.update(chunk)
        size += len(chunk)
        if len(head) < _CAPTURE_STREAM_BYTES:
            head += chunk[: _CAPTURE_STREAM_BYTES - len(head)]
    return bytes(head), size


def _capture_run(store: Path, cwd: Path, command: str, *, timeout: int) -> dict[str, object]:
    """Run one reviewer command, record its full capture digest in the store, and return what to cite.

    The digest is SHA-256 of all stdout bytes followed by all stderr bytes. The
    command runs in its own session with no stdin and output to files; when bash
    exits, its timeout passes, or the helper is signalled, the session is killed.
    """

    try:
        report_command(command)
    except TribunalError:
        raise TribunalError("CAPTURE_COMMAND_INVALID") from None
    if not cwd.is_absolute() or not 1 <= timeout <= _CAPTURE_TIMEOUT_SECONDS:
        raise TribunalError("CAPTURE_COMMAND_INVALID")
    if not store.is_absolute():
        raise TribunalError("CAPTURE_COMMAND_INVALID")
    descriptor = _capture_store(store)
    try:
        if sum(1 for name in os.listdir(descriptor) if _CAPTURE_RECORD.fullmatch(name)) >= _CAPTURE_RECORDS:
            raise TribunalError("CAPTURE_STORE_UNSAFE")
        try:
            directory = cwd.resolve(strict=True)
        except OSError:
            raise TribunalError("CAPTURE_COMMAND_INVALID") from None
        if not directory.is_dir():
            raise TribunalError("CAPTURE_COMMAND_INVALID")
        head = _capture_head(directory)
        with tempfile.TemporaryFile() as out_file, tempfile.TemporaryFile() as err_file:
            _become_subreaper()
            process = subprocess.Popen(
                ["/bin/bash", "-c", command], cwd=directory, stdin=subprocess.DEVNULL,
                stdout=out_file, stderr=err_file, start_new_session=True,
            )

            def stop(signum, frame):
                _kill_session(process)
                raise SystemExit(128 + signum)

            previous = {
                number: signal.signal(number, stop)
                for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
            }
            timed_out = limited = False
            deadline = time.monotonic() + timeout
            try:
                # Only the captured streams are bounded; files the command writes are not.
                while process.poll() is None:
                    written = os.fstat(out_file.fileno()).st_size + os.fstat(err_file.fileno()).st_size
                    if written > _CAPTURE_OUTPUT_BYTES:
                        limited = True
                        break
                    if time.monotonic() >= deadline:
                        timed_out = True
                        break
                    time.sleep(0.02)
            finally:
                # Background children the command left behind die with its session.
                _kill_session(process)
                process.wait()
                _reap_children()
                for number, handler in previous.items():
                    signal.signal(number, handler)
            exit_code = 124 if timed_out else process.returncode
            digest = hashlib.sha256()
            stdout, stdout_bytes = _read_capture(out_file, digest)
            stderr, stderr_bytes = _read_capture(err_file, digest)
        stdout_text = stdout.decode("utf-8", "replace")
        stderr_text = stderr.decode("utf-8", "replace")
        # The record holds the whole captured output only when nothing was cut.
        complete = not limited and stdout_bytes == len(stdout) and stderr_bytes == len(stderr)
        record = json.dumps({
            "schema": 1, "helper": str(Path(__file__).resolve()), "command": command,
            "cwd": str(directory), "head": head, "exit_code": exit_code, "timed_out": timed_out,
            "capture_sha256": digest.hexdigest(), "stdout_bytes": stdout_bytes,
            "stderr_bytes": stderr_bytes, "output_limited": limited, "complete": complete,
            "stdout": stdout_text, "stderr": stderr_text,
        }, ensure_ascii=False).encode("utf-8")
        if len(record) > _CAPTURE_RECORD_BYTES:
            raise TribunalError("CAPTURE_COMMAND_INVALID")
        target = os.open(
            f"capture-{secrets.token_hex(16)}.json",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=descriptor,
        )
        with os.fdopen(target, "wb") as handle:
            handle.write(record)
    finally:
        os.close(descriptor)
    stdout_excerpt = citable_excerpt(stdout_text, _CAPTURE_EXCERPT_CHARACTERS)
    stderr_excerpt = citable_excerpt(stderr_text, _CAPTURE_EXCERPT_CHARACTERS)

    def tail(text: str, whole: bool) -> str:
        # Only a stream recorded whole holds its end; an end that is the whole stream adds nothing.
        excerpt = citable_tail_excerpt(text, _CAPTURE_EXCERPT_CHARACTERS) if whole and not limited else ""
        return "" if excerpt == text else excerpt

    return {
        "command": command,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "capture_sha256": digest.hexdigest(),
        "stdout_excerpt": stdout_excerpt,
        "stderr_excerpt": stderr_excerpt,
        "truncated": not complete or stdout_excerpt != stdout_text or stderr_excerpt != stderr_text,
        "stdout_tail_excerpt": tail(stdout_text, stdout_bytes == len(stdout)),
        "stderr_tail_excerpt": tail(stderr_text, stderr_bytes == len(stderr)),
    }


def _capture_records(store: Path) -> tuple[CaptureRecord, ...]:
    """Return the captures this installed helper recorded in the store.

    A file that is not an owner-only regular record written by this same helper
    attests nothing and is skipped.
    """

    helper = str(Path(__file__).resolve())
    descriptor = _capture_store(store)
    records = []
    try:
        names = sorted(name for name in os.listdir(descriptor) if _CAPTURE_RECORD.fullmatch(name))
        if len(names) > _CAPTURE_RECORDS:
            raise TribunalError("CAPTURE_STORE_UNSAFE")
        for name in names:
            try:
                target = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
            except OSError:
                continue
            with os.fdopen(target, "rb") as handle:
                info = os.fstat(handle.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_size > _CAPTURE_RECORD_BYTES
                ):
                    continue
                try:
                    value = json.loads(handle.read(_CAPTURE_RECORD_BYTES + 1).decode("utf-8"))
                except (ValueError, RecursionError):
                    continue
            if not isinstance(value, dict) or value.get("schema") != 1 or value.get("helper") != helper:
                continue
            command, head, exit_code = value.get("command"), value.get("head"), value.get("exit_code")
            digest, stdout, stderr = value.get("capture_sha256"), value.get("stdout"), value.get("stderr")
            complete = value.get("complete")
            if (
                isinstance(command, str)
                and (head is None or isinstance(head, str))
                and isinstance(exit_code, int) and not isinstance(exit_code, bool)
                and isinstance(digest, str)
                and isinstance(stdout, str)
                and isinstance(stderr, str)
                and isinstance(complete, bool)
            ):
                records.append(CaptureRecord(command, head, exit_code, digest, stdout, stderr, complete))
    finally:
        os.close(descriptor)
    return tuple(records)


_CODEX_THREAD_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_CODEX_TASK_NAME = re.compile(r"[a-z0-9_]{1,64}")
# Requests and answers are the only records read; the rest of a controller
# rollout, often hundreds of megabytes, is never decoded.
_CODEX_RECORD_MARKERS = (b'"function_call"', b'"agent_message"')
_CODEX_FINAL_ANSWER = "Message Type: FINAL_ANSWER\n"
# The runtime's own report in place of an answer when a reviewer's turn fails.
_CODEX_TURN_FAILURE = b"Agent errored:"
# A request's result is matched by its call id, so the id must be one Codex issues.
_CODEX_CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _codex_controller_path(meta: dict, thread_id: str) -> str:
    source = meta.get("source")
    if isinstance(source, str):
        return "/root"
    subagent = source.get("subagent") if isinstance(source, dict) else None
    spawn = subagent.get("thread_spawn") if isinstance(subagent, dict) else None
    path = meta.get("agent_path")
    parent = meta.get("parent_thread_id")
    if not isinstance(spawn, dict) or not isinstance(path, str) or not path.startswith("/root/"):
        raise TribunalError("RESPONSE_INVALID")
    parts = path[len("/root/"):].split("/")
    if (
        not all(_CODEX_TASK_NAME.fullmatch(part) for part in parts)
        or spawn.get("agent_path") != path
        or type(spawn.get("depth")) is not int or spawn["depth"] != len(parts)
        or not isinstance(parent, str) or not _CODEX_THREAD_ID.fullmatch(parent)
        or spawn.get("parent_thread_id") != parent or parent == thread_id
    ):
        raise TribunalError("RESPONSE_INVALID")
    return path


def _codex_reply(transcript: Path, thread_id: str, agent: str) -> bytes:
    """Return the exact payload of a Codex reviewer's first final answer to the controller's latest request.

    The transcript is the controller's own rollout, whose first record is the
    controller thread `thread_id`. `agent` is the reviewer's task name, bare or as
    the exact direct-child path that `spawn_agent` returns. The latest request to
    the reviewer must have a recorded result that shows it was accepted; a
    rejected request, such as one refused at the agent thread limit, never
    reached the reviewer. `RESPONSE_PENDING` means the answer or that result is
    not recorded yet, and `RESPONSE_REVIEWER_FAILED` that the runtime reported
    the reviewer's turn as failed. Any other failure means the rollout cannot
    identify exactly one answer from this reviewer.
    """

    if _CODEX_THREAD_ID.fullmatch(thread_id) is None:
        raise TribunalError("RESPONSE_INVALID")
    if not (transcript.name.startswith("rollout-") and transcript.name.endswith(f"-{thread_id}.jsonl")):
        raise TribunalError("RESPONSE_INVALID")
    awaiting_controller_start = False
    no_result = object()
    # The latest request to this reviewer and its recorded result.
    latest = {"call_id": None, "name": None, "marker": None, "result": no_result}

    def keep(number, line):
        if awaiting_controller_start:
            return b'"thread_settings_applied"' in line
        if number == 0 or any(marker in line for marker in _CODEX_RECORD_MARKERS):
            return True
        # Results are read only for the latest request; earlier ones cannot change the answer.
        return latest["marker"] is not None and b'"function_call_output"' in line and latest["marker"] in line

    # A partial last line is a record still being written. While this command
    # runs, the controller sends no request, so ignoring that line cannot change
    # which complete answer replies to the latest request.
    records = _transcript_records(transcript, keep=keep, wait_for_last_line=False)
    seen_calls = set()
    try:
        session = next(records, None)
        meta = session.get("payload") if session is not None else None
        # A subagent's own rollout records its parent in a structured source.
        if (
            session is None
            or session.get("type") != "session_meta"
            or not isinstance(meta, dict)
            or meta.get("id") != thread_id
        ):
            raise TribunalError("RESPONSE_INVALID")
        controller = _codex_controller_path(meta, thread_id)
        name = agent.removeprefix(controller + "/")
        if not _CODEX_TASK_NAME.fullmatch(name):
            raise TribunalError("RESPONSE_INVALID")
        sender = f"{controller}/{name}"
        # A nested rollout can begin with a copy of the parent's history.
        awaiting_controller_start = controller != "/root"
        requested = False
        answer = None
        unattributable = False
        for record in records:
            payload = record.get("payload")
            if awaiting_controller_start:
                if (record.get("type") == "event_msg" and isinstance(payload, dict)
                        and payload.get("type") == "thread_settings_applied" and payload.get("thread_id") == thread_id):
                    awaiting_controller_start = False
                continue
            if record.get("type") != "response_item" or not isinstance(payload, dict):
                continue
            if payload.get("type") == "function_call" and payload.get("name") in ("spawn_agent", "followup_task"):
                if controller != "/root" and payload.get("namespace") != "collaboration":
                    continue
                encoded = payload.get("arguments")
                try:
                    arguments = json.loads(encoded) if isinstance(encoded, str) else None
                except (ValueError, RecursionError):
                    raise TribunalError("RESPONSE_INVALID") from None
                if not isinstance(arguments, dict):
                    raise TribunalError("RESPONSE_INVALID")
                # A spawn names the reviewer's task; a follow-up targets it by name or path.
                targets_reviewer = False
                if payload["name"] == "spawn_agent":
                    targets_reviewer = arguments.get("task_name") == name
                else:
                    target = arguments.get("target")
                    if not isinstance(target, str) or not (
                        target.startswith("/root/") or _CODEX_TASK_NAME.fullmatch(target)
                    ):
                        # An agent id, or anything else that names no task, may address
                        # this reviewer once it has been asked for an answer. A later spawn
                        # does not clear it: the rollout cannot show that spawn was accepted.
                        unattributable = unattributable or requested
                    else:
                        targets_reviewer = target in (name, sender)
                if targets_reviewer:
                    call_id = payload.get("call_id")
                    if not isinstance(call_id, str) or _CODEX_CALL_ID.fullmatch(call_id) is None or call_id in seen_calls:
                        raise TribunalError("RESPONSE_INVALID")
                    seen_calls.add(call_id)
                    requested, answer = True, None
                    latest.update(call_id=call_id, name=payload["name"], marker=f'"{call_id}"'.encode(), result=no_result)
            elif payload.get("type") == "function_call_output" and latest["call_id"] is not None and payload.get("call_id") == latest["call_id"]:
                if latest["result"] is not no_result:
                    raise TribunalError("RESPONSE_INVALID")
                latest["result"] = payload.get("output")
            elif payload.get("type") == "agent_message" and payload.get("author") == sender:
                content = payload.get("content")
                first = content[0] if isinstance(content, list) and content else None
                text = first.get("text") if isinstance(first, dict) else None
                # Other message types, such as progress messages, are not answers.
                is_answer = not isinstance(text, str) or text.startswith(_CODEX_FINAL_ANSWER)
                if requested and answer is None and is_answer:
                    answer = payload
    finally:
        records.close()
    if not requested or unattributable:
        raise TribunalError("RESPONSE_INVALID")
    outcome = latest["result"]
    if outcome is no_result:
        raise TribunalError("RESPONSE_PENDING")
    # An accepted spawn reports the new task's path; an accepted follow-up reports nothing.
    if latest["name"] == "followup_task":
        accepted = outcome == ""
    else:
        try:
            spawned = json.loads(outcome) if isinstance(outcome, str) else None
        except (ValueError, RecursionError):
            spawned = None
        accepted = isinstance(spawned, dict) and spawned.get("task_name") == sender
    if not accepted:
        raise TribunalError("RESPONSE_INVALID")
    if answer is None:
        raise TribunalError("RESPONSE_PENDING")
    envelope = f"{_CODEX_FINAL_ANSWER}Task name: {controller}\nSender: {sender}\nPayload:\n"
    content = answer.get("content")
    block = content[0] if isinstance(content, list) and len(content) == 1 else None
    text = block.get("text") if isinstance(block, dict) and block.get("type") == "input_text" else None
    if answer.get("recipient") != controller or not isinstance(text, str) or not text.startswith(envelope):
        raise TribunalError("RESPONSE_INVALID")
    try:
        reply = text[len(envelope):].encode("utf-8")
    except UnicodeEncodeError:
        raise TribunalError("RESPONSE_INVALID") from None
    if reply.startswith(_CODEX_TURN_FAILURE):
        raise TribunalError("RESPONSE_REVIEWER_FAILED")
    return reply


def _write_private_response(path: Path, data: bytes) -> None:
    """Create `path` as a new current-user `0600` file holding exactly `data`."""

    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise TribunalError("RESPONSE_OUTPUT_EXISTS") from None
    except OSError:
        raise TribunalError("RESPONSE_OUTPUT_UNSAFE") from None
    try:
        os.fchmod(descriptor, 0o600)
        view = memoryview(data)
        while view:
            view = view[os.write(descriptor, view):]
        os.fsync(descriptor)
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or os.pread(descriptor, len(data) + 1, 0) != data
        ):
            raise TribunalError("RESPONSE_OUTPUT_UNSAFE")
    except (OSError, TribunalError):
        # Remove only the file this call created, never one that replaced it.
        try:
            current = os.stat(path, follow_symlinks=False)
            created = os.fstat(descriptor)
            if (current.st_dev, current.st_ino) == (created.st_dev, created.st_ino):
                os.unlink(path)
        except OSError:
            pass
        raise TribunalError("RESPONSE_OUTPUT_UNSAFE") from None
    finally:
        os.close(descriptor)


def _report_projection(
    reviewer: Reviewer, round_number: int, status: str, digest: str
) -> dict[str, object]:
    if status not in {"stored", "valid"}:
        raise TribunalError("VERDICT_INVALID")
    return {
        "reviewer": reviewer.value,
        "round": round_number,
        "status": status,
        "raw_sha256": digest,
    }


def _require_all_pending(verdict, reviewer: Reviewer | None = None) -> None:
    active = (
        verdict.policy.active_reviewers
        if verdict.schema == VERDICT_SCHEMA_VERSION and verdict.policy is not None
        else tuple("ABC")
    )
    if reviewer is not None and reviewer.value not in active:
        raise TribunalError("REVIEWER_DISABLED")
    if verdict.gate.status.value != "in_progress" or any(
        verdict.reviewers[key].status != "pending" for key in active
    ):
        raise TribunalError("ROUND_NOT_IN_PROGRESS")


def _snapshot_equal(verdict, snapshot) -> bool:
    return (
        verdict.repository,
        verdict.base_ref,
        verdict.base_sha,
        verdict.head_ref,
        verdict.head_sha,
        verdict.merge_base_sha,
        verdict.diff_sha256,
    ) == (
        snapshot.repository,
        snapshot.base_ref,
        snapshot.base_sha,
        snapshot.head_ref,
        snapshot.head_sha,
        snapshot.merge_base_sha,
        snapshot.diff_sha256,
    )


def _intensity_grant(cwd, arguments, *, wall_clock=utc_now):
    """Record a human grant, typed at a terminal or relayed from the user's prompt answer.

    A relayed grant (#166) records the value the user chose when the agent asked,
    right after showing the preview; the agent never picks it. Either way the grant
    binds the snapshot it was recorded for, and `begin` ignores it once that changes.
    """
    if arguments.revoke:
        # A keep-floor answer removes any earlier grant for this repository.
        if (arguments.intensity, arguments.reason) != (None, None) or arguments.relayed:
            raise TribunalError("GRANT_INVALID")
        return {"revoked": intensity_grant.revoke_grant(cwd)}
    if arguments.intensity is None or arguments.reason is None:
        raise TribunalError("GRANT_INVALID")
    relayed = arguments.relayed
    if not relayed and not sys.stdin.isatty():
        raise TribunalError("GRANT_TTY_REQUIRED")
    raw = arguments.intensity
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdigit() or (
        len(raw) > 1 and raw.startswith("0")
    ) or int(raw) > 100:
        raise TribunalError("GRANT_INVALID")
    value = int(raw)
    snapshot, policy = preview_policy(
        cwd, base=arguments.base, runtime=arguments.runtime, now=wall_clock
    )
    validate_grant_lowering(policy.risk_floor, value)
    if relayed:
        return intensity_grant.record_grant(
            cwd, snapshot=snapshot, policy=policy, value=value,
            reason=arguments.reason, now=wall_clock, channel="relayed",
        )
    requested_mode = intensity_mode(value)
    floor_mode = intensity_mode(policy.risk_floor)
    sys.stderr.write(
        "pre-pr-tribunal review-mode grant\n"
        f"  head {snapshot.head_sha}  base {snapshot.base_ref} {snapshot.base_sha[:12]}\n"
        f"  risk_floor: {policy.risk_floor}  floor mode: {floor_mode.value}\n"
        f"  current effective_intensity: {policy.effective_intensity}  current mode: {policy.mode.value}\n"
        f"  proposed effective_intensity: {value}  resulting mode: {requested_mode.value}\n"
        f"  mode transition from floor: {floor_mode.value} -> {requested_mode.value}\n"
        "  mapping: 0=off, 1-66=single, 67-100=iterative\n"
        "  off skips review; single runs one decision round; iterative allows up to three decision rounds\n"
        "  scores within a mode do not change review depth or reviewer selection\n"
        "  numeric scores can still affect policy floors and same-snapshot transition checks\n"
        f"  reasons: {', '.join(policy.reasons)}\n"
        f"  changed paths: {len(snapshot.initial_paths)}\n"
        "Type 'lower' to switch this snapshot below its floor: "
    )
    sys.stderr.flush()
    if sys.stdin.readline().strip() != "lower":
        raise TribunalError("GRANT_CONFIRMATION_MISMATCH")
    return intensity_grant.record_grant(
        cwd, snapshot=snapshot, policy=policy, value=value,
        reason=arguments.reason, now=wall_clock,
    )


def _pr_override_grant(cwd, arguments, *, wall_clock=utc_now):
    """Record one user-approved exception for a terminal non-pass verdict."""
    if arguments.revoke:
        if (
            arguments.reason is not None
            or arguments.verdict_sha256 is not None
            or arguments.relayed
        ):
            raise TribunalError("PR_OVERRIDE_GRANT_INVALID")
        return {"revoked": pr_override_grant.revoke_grant(cwd)}
    if arguments.reason is None:
        raise TribunalError("PR_OVERRIDE_GRANT_INVALID")
    if not arguments.relayed and not sys.stdin.isatty():
        raise TribunalError("PR_OVERRIDE_GRANT_TTY_REQUIRED")
    if arguments.relayed:
        if arguments.verdict_sha256 is None:
            raise TribunalError("PR_OVERRIDE_GRANT_INVALID")
        expected_verdict_sha256 = arguments.verdict_sha256
    else:
        if arguments.verdict_sha256 is not None:
            raise TribunalError("PR_OVERRIDE_GRANT_INVALID")
        binding = pr_override_grant.preview_grant_binding(
            cwd, runtime=arguments.runtime
        )
        sys.stderr.write(
            "pre-pr-tribunal one-shot PR override\n"
            f"  head {binding['head_sha']}  diff {binding['diff_sha256']}\n"
            f"  verdict {binding['verdict_sha256']}\n"
            f"  round {binding['round']}  status {binding['gate']['status']}  "
            f"blockers {binding['gate']['blocking_count']}\n"
            "Type 'override' to allow one canonical PR create attempt: "
        )
        sys.stderr.flush()
        if sys.stdin.readline().strip() != "override":
            raise TribunalError("PR_OVERRIDE_CONFIRMATION_MISMATCH")
        expected_verdict_sha256 = binding["verdict_sha256"]
    return pr_override_grant.record_grant(
        cwd,
        runtime=arguments.runtime,
        expected_verdict_sha256=expected_verdict_sha256,
        reason=arguments.reason,
        channel="relayed" if arguments.relayed else "tty",
        now=wall_clock,
    )


def _re_review_grant(cwd, arguments, *, wall_clock=utc_now):
    if arguments.revoke:
        if any(
            value is not None
            for value in (
                arguments.base, arguments.runtime, arguments.round,
                arguments.decisions, arguments.verdict_sha256,
                arguments.binding_sha256, arguments.reason,
                arguments.evidence_bundle,
                arguments.intensity, arguments.intensity_requester,
                arguments.intensity_reason,
            )
        ) or arguments.relayed:
            raise TribunalError("RE_REVIEW_GRANT_INVALID")
        return {"revoked": round_grant.revoke_grant(cwd)}
    if (
        arguments.base is None
        or arguments.runtime is None
        or arguments.round is None
        or arguments.reason is None
    ):
        raise TribunalError("RE_REVIEW_GRANT_INVALID")
    if not arguments.relayed and not sys.stdin.isatty():
        raise TribunalError("RE_REVIEW_GRANT_TTY_REQUIRED")
    if arguments.relayed:
        if (
            arguments.verdict_sha256 is None
            or arguments.binding_sha256 is None
        ):
            raise TribunalError("RE_REVIEW_GRANT_INVALID")
        expected_verdict = arguments.verdict_sha256
        expected_binding = arguments.binding_sha256
    else:
        if (
            arguments.verdict_sha256 is not None
            or arguments.binding_sha256 is not None
        ):
            raise TribunalError("RE_REVIEW_GRANT_INVALID")
        binding = round_grant.preview_grant_binding(
            cwd, base=arguments.base, runtime=arguments.runtime,
            round_number=arguments.round, decisions_path=arguments.decisions,
            intensity_values=arguments.intensity,
            intensity_requester=arguments.intensity_requester,
            intensity_reason=arguments.intensity_reason,
            evidence_bundle_sha256=arguments.evidence_bundle,
            now=wall_clock,
        )
        target = binding["target"]
        policy = target["policy"]
        sys.stderr.write(
            "pre-pr-tribunal one-shot re-review approval\n"
            f"  prior verdict {binding['verdict_sha256']}\n"
            f"  binding {binding['binding_sha256']}\n"
            f"  target head {target['head_sha']}  diff {target['diff_sha256']}\n"
            f"  target round {target['round']}  runtime {target['runtime']}\n"
            f"  mode {policy['mode']}  intensity {policy['effective_intensity']}\n"
            f"  reviewers {','.join(target['active_reviewers']) or 'none'}\n"
            f"  decisions {target['decisions_sha256'] or 'none'}\n"
            "  evidence "
            f"{json.dumps(target['evidence'], ensure_ascii=False, separators=(',', ':'), sort_keys=True)}\n"
            "Type 're-review' to allow this exact begin once: "
        )
        sys.stderr.flush()
        if sys.stdin.readline().strip() != "re-review":
            raise TribunalError("RE_REVIEW_CONFIRMATION_MISMATCH")
        expected_verdict = binding["verdict_sha256"]
        expected_binding = binding["binding_sha256"]
    return round_grant.record_grant(
        cwd,
        base=arguments.base,
        runtime=arguments.runtime,
        round_number=arguments.round,
        decisions_path=arguments.decisions,
        intensity_values=arguments.intensity,
        intensity_requester=arguments.intensity_requester,
        intensity_reason=arguments.intensity_reason,
        evidence_bundle_sha256=arguments.evidence_bundle,
        expected_verdict_sha256=expected_verdict,
        expected_binding_sha256=expected_binding,
        reason=arguments.reason,
        channel="relayed" if arguments.relayed else "tty",
        now=wall_clock,
    )


def main(argv: list[str] | None = None, *, wall_clock=utc_now, monotonic_ns=time.monotonic_ns) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    cwd = Path.cwd()
    exit_status = 0
    try:
        if arguments.command == 'evidence-capture':
            argv = arguments.argv
            if argv[:1] == ['--']:
                argv = argv[1:]
            payload = evidence_runtime.capture_evidence(cwd, base=arguments.base,
                profile=arguments.profile, command_cwd=arguments.cwd, argv=argv,
                timeout_seconds=arguments.timeout)
            payload['reusable'] = 'receipt_sha256' in payload and payload.get('freshness') == 'deterministic'
            actual_exit = payload['exit_code']
            exit_status = (min(255, actual_exit) if actual_exit > 0 else min(255, 128 - actual_exit)) if actual_exit else (1 if actual_exit is None else 0)
            if payload['timed_out']:
                exit_status = 124
            elif 'receipt_sha256' not in payload:
                exit_status = exit_status or 1
        elif arguments.command == 'evidence-freeze':
            payload = evidence_runtime.freeze_evidence(cwd, base=arguments.base, receipt_sha256s=arguments.receipt)
        elif arguments.command == 'evidence-project':
            payload = evidence_lifecycle.project_evidence(cwd, reviewer_root=arguments.reviewer_root)
        elif arguments.command == 'evidence-verify' and (arguments.context is not None or arguments.context_sha is not None):
            if arguments.context is None or arguments.context_sha is None:
                raise TribunalError('EVIDENCE_CONTEXT_REQUIRED')
            payload = evidence_lifecycle.verify_detached_evidence(cwd, bundle_sha256=arguments.bundle,
                context_path=arguments.context, expected_context_sha256=arguments.context_sha)
        elif arguments.command == 'evidence-verify':
            # Standalone facts can establish eligibility, never round authority.
            bundle = evidence_store.read_bundle(cwd, arguments.bundle)
            verified = evidence_runtime.verify_evidence(cwd, bundle_sha256=arguments.bundle,
                expected_binding=bundle['binding'])
            payload = {'bundle_sha256': arguments.bundle, 'round_authority': False,
                'eligible': [entry['id'] for entry in verified['eligible']], 'rejected': verified['rejected']}
        elif arguments.command == "begin":
            verdict, observation = _begin_with_telemetry(
                cwd, arguments, wall_clock=wall_clock, monotonic_ns=monotonic_ns,
            )
            payload = {
                "schema": 1,
                "round": verdict.round,
                "snapshot": snapshot_projection(verdict),
                "initial_paths": list(verdict.initial_paths),
                "gate": verdict.gate.to_json(),
                "telemetry": observation,
            }
            if verdict.policy is not None:
                payload["policy"] = verdict.policy.to_json()
                payload["active_reviewers"] = list(verdict.policy.active_reviewers)
        elif arguments.command == "policy-preview":
            # Predicts the policy only: stored verdict state is not read, so this
            # never says whether `begin` will accept the snapshot.
            snapshot, policy = preview_policy(
                cwd, base=arguments.base, runtime=arguments.runtime,
                intensity_values=arguments.intensity,
                intensity_requester=arguments.intensity_requester,
                intensity_reason=arguments.intensity_reason,
            )
            payload = {
                "schema": 1,
                "round_authority": False,
                "begin_admissible": "not-evaluated",
                "snapshot": {
                    "repository": snapshot.repository,
                    "base": {"ref": snapshot.base_ref, "sha": snapshot.base_sha},
                    "head_ref": snapshot.head_ref,
                    "head_sha": snapshot.head_sha,
                    "merge_base_sha": snapshot.merge_base_sha,
                    "diff_sha256": snapshot.diff_sha256,
                },
                "policy": policy.to_json(),
                "active_reviewers": list(policy.active_reviewers),
            }
        elif arguments.command == "auto-run-preview":
            payload = auto_run.preview(
                cwd,
                base=arguments.base,
                runtime=arguments.runtime,
                now=wall_clock,
            )
        elif arguments.command == "auto-run-grant":
            if not arguments.relayed:
                if not sys.stdin.isatty():
                    raise TribunalError("AUTO_RUN_TTY_REQUIRED")
                confirmation = arguments.choice
                if confirmation not in auto_run._CHOICES:
                    raise TribunalError("AUTO_RUN_CONSENT_REQUIRED")
                binding = auto_run.preview(
                    cwd,
                    base=arguments.base,
                    runtime=arguments.runtime,
                    now=wall_clock,
                )
                policy = binding["policy"]
                models = ", ".join(
                    f"{reviewer}={policy['reviewers'][reviewer]['model']}"
                    for reviewer in binding["active_reviewers"]
                )
                paths = ", ".join(
                    json.dumps(path, ensure_ascii=False)
                    for path in binding["snapshot"]["initial_paths"]
                )
                sys.stderr.write(
                    "pre-pr-tribunal bounded auto-run consent\n"
                    f"  repository {binding['snapshot']['repository']}  runtime {binding['runtime']}\n"
                    f"  branch {binding['snapshot']['head_ref']}\n"
                    f"  head {binding['snapshot']['head_sha']}  base {binding['snapshot']['base_ref']}\n"
                    f"  base SHA {binding['snapshot']['base_sha']}  diff {binding['snapshot']['diff_sha256']}\n"
                    f"  intensity {policy['effective_intensity']}  mode {policy['mode']}  risk floor {policy['risk_floor']}\n"
                    f"  reviewers {models}  maximum rounds 3 (including initial review)\n"
                    f"  allowed paths: {paths}\n"
                    "  scope: fix blockers, run focused tests, create necessary fix commits, and re-review\n"
                    "  policy, runtime, contract, base, reviewers and prior verdict remain bound\n"
                    "  estimated elapsed time/cost: unknown; includes up to three reviews plus validation\n"
                    "  stop on PASS, inconclusive/unverified evidence, provider failure/quota, pending/integrity errors, scope drift, cancel/revocation, or round 3\n"
                    "  this grants no PR creation or merge authority\n"
                    f"Type {json.dumps(confirmation, ensure_ascii=False)} to authorize this bounded run: "
                )
                sys.stderr.flush()
                if sys.stdin.readline().strip() != confirmation:
                    raise TribunalError("AUTO_RUN_CONFIRMATION_MISMATCH")
            payload = auto_run.record_grant(
                cwd,
                base=arguments.base,
                runtime=arguments.runtime,
                expected_binding_sha256=arguments.binding_sha256,
                choice=arguments.choice,
                reason=arguments.reason,
                channel="relayed" if arguments.relayed else "tty",
                now=wall_clock,
            )
        elif arguments.command == "auto-run-successor-preview":
            payload = auto_run.successor_preview(
                cwd,
                predecessor_id=arguments.auto_run,
                base=arguments.base,
                runtime=arguments.runtime,
                now=wall_clock,
            )
        elif arguments.command == "auto-run-successor-grant":
            if not arguments.relayed:
                if not sys.stdin.isatty():
                    raise TribunalError("AUTO_RUN_TTY_REQUIRED")
                confirmation = arguments.choice
                binding = auto_run.successor_preview(
                    cwd,
                    predecessor_id=arguments.auto_run,
                    base=arguments.base,
                    runtime=arguments.runtime,
                    now=wall_clock,
                )
                auto_run._check_successor_choice(binding, confirmation)
                if binding["binding_sha256"] != arguments.binding_sha256:
                    raise TribunalError("AUTO_RUN_SUCCESSOR_BINDING_CHANGED")
                if "base_advance" in binding:
                    sys.stderr.write(json.dumps(binding, ensure_ascii=False, indent=2) + "\n")
                predecessor = binding["predecessor"]
                same_head = binding.get("same_head")
                unsealed = ", ".join(
                    item["reviewer"] + (
                        f" (rejected answers kept: {item['rejected_answers']})"
                        if item["rejected_answers"] else ""
                    ) + (
                        f" (fixes not yet accepted: {' '.join(item['unconfirmed_fixes'])})"
                        if item["unconfirmed_fixes"] else ""
                    )
                    for item in (same_head or {}).get("unsealed_reviewers", ())
                )
                restart = "" if same_head is None else (
                    f"  same commit {same_head['head_sha']}, stopped with {same_head['stop_reason']}\n"
                    f"  reviewers without an accepted report: {unsealed or 'none'}\n"
                    "  an unsubmitted answer is not visible here; check it for findings first\n"
                )
                sys.stderr.write(
                    "pre-pr-tribunal stopped-run successor consent\n"
                    f"  predecessor {predecessor['id']}  consumed rounds {predecessor['consumed_rounds']}\n"
                    f"  successor head {binding['snapshot']['head_sha']}  diff {binding['snapshot']['diff_sha256']}\n"
                    f"  remaining rounds {binding['max_rounds']}  reviewers {', '.join(binding['active_reviewers'])}\n"
                    f"{restart}"
                    "  prior evidence is retained; a fresh independent review is required before the PR gate opens\n"
                    f"Type {json.dumps(confirmation, ensure_ascii=False)} to authorize this successor: "
                )
                sys.stderr.flush()
                if sys.stdin.readline().strip() != confirmation:
                    raise TribunalError("AUTO_RUN_CONFIRMATION_MISMATCH")
            payload = auto_run.record_successor_grant(
                cwd,
                predecessor_id=arguments.auto_run,
                base=arguments.base,
                runtime=arguments.runtime,
                expected_binding_sha256=arguments.binding_sha256,
                choice=arguments.choice,
                reason=arguments.reason,
                channel="relayed" if arguments.relayed else "tty",
                now=wall_clock,
            )
        elif arguments.command == "auto-run-status":
            payload = auto_run.status(cwd, auto_run_id=arguments.auto_run)
        elif arguments.command == "auto-run-stop":
            payload = auto_run.stop(
                cwd,
                auto_run_id=arguments.auto_run,
                reason=arguments.reason,
                now=wall_clock,
            )
        elif arguments.command == "intensity-grant":
            payload = _intensity_grant(cwd, arguments, wall_clock=wall_clock)
        elif arguments.command == "pr-override-grant":
            payload = _pr_override_grant(cwd, arguments, wall_clock=wall_clock)
        elif arguments.command == "pr-override-preview":
            payload = pr_override_grant.preview_grant_binding(
                cwd, runtime=arguments.runtime
            )
        elif arguments.command == "re-review-preview":
            payload = round_grant.preview_grant_binding(
                cwd, base=arguments.base, runtime=arguments.runtime,
                round_number=arguments.round, decisions_path=arguments.decisions,
                intensity_values=arguments.intensity,
                intensity_requester=arguments.intensity_requester,
                intensity_reason=arguments.intensity_reason,
                evidence_bundle_sha256=arguments.evidence_bundle,
                now=wall_clock,
            )
        elif arguments.command == "re-review-grant":
            payload = _re_review_grant(cwd, arguments, wall_clock=wall_clock)
        elif arguments.command.startswith("telemetry-"):
            payload = _telemetry_command(cwd, arguments, wall_clock=wall_clock, monotonic_ns=monotonic_ns)
        elif arguments.command == "context":
            verdict = read_verdict(cwd)
            reviewer = Reviewer(arguments.reviewer)
            payload = (
                reviewer_context_body(verdict, reviewer)
                if verdict.schema == 1
                else reviewer_context_envelope(verdict, reviewer)
            )
        elif arguments.command == "capture-run":
            payload = _capture_run(
                arguments.store, arguments.cwd, arguments.shell_command, timeout=arguments.timeout,
            )
        elif arguments.command == "submit-report":
            raw = _report_stdin()
            receipt = _submit_with_telemetry(
                cwd,
                arguments,
                raw,
                captures=None if arguments.captures is None else _capture_records(arguments.captures),
                wall_clock=wall_clock,
                monotonic_ns=monotonic_ns,
            )
            payload = {
                "reviewer": receipt.reviewer.value,
                "round": receipt.round,
                "state": "sealed",
                "raw_sha256": receipt.raw_sha256,
                "context_sha256": receipt.context_sha256,
                "report_contract_version": receipt.report_contract_version,
                "attempt": receipt.attempt,
                "provenance": receipt.provenance,
            }
        elif arguments.command == "reviewer-response":
            # Only a Codex controller names the thread whose rollout it reads.
            if (arguments.runtime == "codex") != (arguments.thread_id is not None):
                parser.error("--thread-id")
            data = (
                _codex_reply(arguments.transcript, arguments.thread_id, arguments.agent)
                if arguments.runtime == "codex"
                else _claude_reply(arguments.transcript, arguments.agent)
            )
            _write_private_response(arguments.output, data)
            payload = {
                "runtime": arguments.runtime,
                "agent": arguments.agent,
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        elif arguments.command == "record-failure":
            slot = record_reviewer_failure(
                cwd,
                reviewer=Reviewer(arguments.reviewer),
                reason_code=arguments.reason,
            )
            payload = {
                "state": slot.status,
                "attempt_count": slot.attempt_count,
                "last_error": slot.last_error,
            }
        elif arguments.command == "migrate-legacy-pending":
            migrated = migrate_legacy_pending_round(cwd)
            payload = {
                "round": migrated.round,
                "reviewers": dict(migrated.reviewers),
            }
        elif arguments.command == "migrate-v2-pending":
            migrated = migrate_v2_pending_round(cwd)
            payload = {
                "round": migrated.round,
                "reviewers": dict(migrated.reviewers),
                "telemetry_history": migrated.telemetry_history,
            }
        elif arguments.command == "store-report":
            receipt = store_reviewer_report(
                cwd,
                reviewer=Reviewer(arguments.reviewer),
                raw=_report_stdin(),
                replace_pending_recovery=arguments.replace_pending_recovery,
            )
            payload = _report_projection(
                receipt.reviewer, receipt.round, "stored", receipt.raw_sha256
            )
        elif arguments.command == "validate-report":
            reviewer = Reviewer(arguments.reviewer)
            if arguments.source == "stored":
                parsed, digest = validate_stored_reviewer_report(
                    cwd, reviewer=reviewer
                )
                payload = _report_projection(reviewer, parsed.round, "valid", digest)
            else:
                verdict = read_verdict(cwd)
                _require_all_pending(verdict, reviewer)
                snapshot = capture_snapshot(cwd, verdict.base_ref)
                if not _snapshot_equal(verdict, snapshot):
                    raise TribunalError("SNAPSHOT_CHANGED")
                _parsed, digest = validate_report_bytes(
                    _report_stdin(),
                    expected_reviewer=reviewer,
                    expected_round=verdict.round,
                    snapshot=snapshot, base_advance=verdict.base_advance,
                )
                payload = _report_projection(reviewer, verdict.round, "valid", digest)
        elif arguments.command == "finalize":
            supplied = {
                key: value
                for key, value in {
                    "A": arguments.reviewer_a,
                    "B": arguments.reviewer_b,
                    "C": arguments.reviewer_c,
                }.items()
                if value is not None
            }
            reviewer_paths = supplied or None
            verdict = finalize_round(
                cwd,
                reviewer_paths=reviewer_paths,
            )
            payload = _status(verdict)
        else:
            payload = _status(read_verdict(cwd))
    except TribunalError as error:
        code = (
            error.code
            if isinstance(error.code, str)
            and error.code.isascii()
            and error.code.replace("_", "").isalnum()
            else "VERDICT_INVALID"
        )
        if arguments.command.startswith('evidence-'):
            sys.stdout.write(json.dumps({'reason_code': code[:64]}) + '\n')
        else:
            first_line = f"PRE_PR_TRIBUNAL:{code[:64]}\n"
            sys.stderr.write(first_line + _retry_detail(arguments, error, first_line))
        return 1
    except Exception:
        if arguments.command.startswith('evidence-'):
            sys.stdout.write('{"reason_code":"EVIDENCE_INVALID"}\n')
        else:
            sys.stderr.write("PRE_PR_TRIBUNAL:VERDICT_INVALID\n")
        return 1
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    )
    return exit_status


if __name__ == "__main__":
    raise SystemExit(main())
