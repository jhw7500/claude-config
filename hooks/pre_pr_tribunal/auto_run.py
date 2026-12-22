"""Explicit, snapshot-bound authorization for a bounded Tribunal run chain."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess

from . import model as m
from .git_state import DIFF_ARGUMENTS, _command_output, capture_snapshot
from .review_context import current_contract_binding
from .review_store import (
    atomic_create_bytes,
    atomic_replace_bytes,
    check_ignored,
    locked_review,
    open_directory,
    preflight_review_directory,
    read_named_file,
    repository_root,
)


STORE_NAME = "auto-runs.json"
ACTIVE_NAME = "auto-run-active.json"
MAX_STORE_BYTES = 256 * 1024
MAX_SUCCESSOR_MANIFEST_BYTES = 256 * 1024
MAX_ROUNDS = 3
_RUN_ID = re.compile(r"[0-9a-f]{32}\Z")
_SHA1 = re.compile(r"[0-9a-f]{40}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_CHOICES = frozenset(("100 자동", "100 auto", "100 automatic"))
_CHANNELS = frozenset(("tty", "relayed"))
_RUNTIMES = frozenset(("claude", "codex"))
_SUCCESSOR_CHOICES = frozenset(("후속 심사 승인", "successor review approved"))
_MAIN_ADVANCE_CHOICE = "main 전진 후속 심사 승인"
_SAME_HEAD_CHOICE = "같은 커밋 후속 심사 승인"
_SUCCESSOR_ARCHIVE = "auto-run-predecessors"
_TREE_ENTRY_LIMIT = 4096
_TREE_BYTE_LIMIT = 128 * 1024 * 1024
_CONTROLLER_STOP_REASONS = frozenset((
    "CANCELLED",
    "INTEGRITY_ERROR",
    "PENDING_TIMEOUT",
    "PROVIDER_FAILURE",
    "QUOTA_EXHAUSTED",
    "SCOPE_CHANGED",
    "USER_STOPPED",
    "VALIDATION_FAILED",
))


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _elapsed_ms(started: object, ended: str) -> int:
    try:
        left = datetime.strptime(str(started), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
        right = datetime.strptime(ended, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except (TypeError, ValueError, OverflowError):
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT") from None
    return max(0, int((right - left).total_seconds() * 1000))


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _tree_digest(directory_fd: int) -> str:
    records: list[list[object]] = []
    total = 0

    def visit(parent_fd: int, prefix: bytes) -> None:
        nonlocal total
        try:
            names = sorted(
                (entry.name for entry in os.scandir(parent_fd)),
                key=os.fsencode,
            )
        except OSError:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
        for name in names:
            raw_name = os.fsencode(name)
            if raw_name in {b".", b".."} or b"/" in raw_name or b"\0" in raw_name:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
            path = raw_name if not prefix else prefix + b"/" + raw_name
            try:
                info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            except OSError:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
            if len(records) >= _TREE_ENTRY_LIMIT:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_TOO_LARGE")
            if stat.S_ISDIR(info.st_mode):
                child_fd = open_directory(
                    parent_fd, name, create=False,
                    code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
                )
                try:
                    opened = os.fstat(child_fd)
                    if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
                    records.append([path.hex(), "directory", stat.S_IMODE(info.st_mode)])
                    visit(child_fd, path)
                finally:
                    os.close(child_fd)
                continue
            if not stat.S_ISREG(info.st_mode):
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
            try:
                file_fd = os.open(
                    name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=parent_fd,
                )
            except OSError:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
            try:
                opened = os.fstat(file_fd)
                if (
                    (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
                    or not stat.S_ISREG(opened.st_mode)
                    or opened.st_uid != os.geteuid()
                    or opened.st_mode & 0o077
                ):
                    raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
                digest = hashlib.sha256()
                size = 0
                while True:
                    chunk = os.read(file_fd, 65536)
                    if not chunk:
                        break
                    size += len(chunk)
                    total += len(chunk)
                    if total > _TREE_BYTE_LIMIT:
                        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_TOO_LARGE")
                    digest.update(chunk)
                if size != opened.st_size:
                    raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
            finally:
                os.close(file_fd)
            records.append([
                path.hex(), "file", stat.S_IMODE(info.st_mode), info.st_size,
                digest.hexdigest(),
            ])

    visit(directory_fd, b"")
    return _digest(records)


def _entry_digest(parent_fd: int, raw_name: bytes) -> dict[str, object]:
    try:
        info = os.stat(raw_name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
    if stat.S_ISDIR(info.st_mode):
        child_fd = open_directory(
            parent_fd, os.fsdecode(raw_name), create=False,
            code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
        )
        try:
            opened = os.fstat(child_fd)
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
            return {
                "kind": "directory",
                "mode": stat.S_IMODE(info.st_mode),
                "sha256": _tree_digest(child_fd),
            }
        finally:
            os.close(child_fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > _TREE_BYTE_LIMIT:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
    try:
        file_fd = os.open(
            raw_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=parent_fd,
        )
    except OSError:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
    try:
        opened = os.fstat(file_fd)
        if (
            (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
            or not stat.S_ISREG(opened.st_mode)
            or opened.st_uid != os.geteuid()
            or opened.st_mode & 0o077
        ):
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
        digest = hashlib.sha256()
        size = 0
        while True:
            chunk = os.read(file_fd, 65536)
            if not chunk:
                break
            size += len(chunk)
            if size > _TREE_BYTE_LIMIT:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_TOO_LARGE")
            digest.update(chunk)
        if size != opened.st_size:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
        return {
            "kind": "file",
            "mode": stat.S_IMODE(opened.st_mode),
            "size": size,
            "sha256": digest.hexdigest(),
        }
    finally:
        os.close(file_fd)


def _verdict_raw(verdict: m.Verdict) -> bytes:
    return json.dumps(
        verdict.to_json(), ensure_ascii=False, separators=(",", ":"), sort_keys=False
    ).encode("utf-8")


def _snapshot(value: m.Snapshot) -> dict[str, object]:
    return {
        "repository": value.repository,
        "base_ref": value.base_ref,
        "base_sha": value.base_sha,
        "head_ref": value.head_ref,
        "head_sha": value.head_sha,
        "merge_base_sha": value.merge_base_sha,
        "diff_sha256": value.diff_sha256,
        "initial_paths": list(value.initial_paths),
    }


def _contract() -> dict[str, int]:
    value = current_contract_binding()
    return {
        "report_text": value.report_text,
        "diff_recipe": value.diff_recipe,
        "verdict_schema": value.verdict_schema,
    }


def _intensity_request() -> m.IntensityRequest:
    from .policy import parse_intensity_request

    return parse_intensity_request(
        ["100"], requester="auto-run-consent", reason="explicit-100-auto"
    )


def _read_prior_locked(review_fd: int) -> tuple[m.Verdict | None, bytes | None]:
    from .verdict_store import _parse_verdict

    try:
        raw = read_named_file(
            review_fd,
            "verdict.json",
            maximum=m.MAX_VERDICT_BYTES,
            missing="VERDICT_MISSING",
            unsafe="VERDICT_FILE_UNSAFE",
            exact_mode=0o600,
        )
    except m.SchemaError as error:
        if error.code == "VERDICT_MISSING":
            return None, None
        raise
    verdict = _parse_verdict(raw)
    if verdict.gate.status is m.GateStatus.IN_PROGRESS:
        raise m.SchemaError("AUTO_RUN_PENDING_VERDICT")
    return verdict, raw


def _binding_locked(
    root: Path,
    review_fd: int,
    *,
    base: str,
    runtime: str,
    now: Callable[[], str],
) -> dict[str, object]:
    if runtime not in _RUNTIMES:
        raise m.SchemaError("RUNTIME_INVALID")
    snapshot = capture_snapshot(root, base, now=now)
    from .policy import resolve_policy

    request = _intensity_request()
    policy = resolve_policy(root, snapshot, runtime=runtime, request=request)
    prior, prior_raw = _read_prior_locked(review_fd)
    binding: dict[str, object] = {
        "repository_root": os.fspath(root),
        "runtime": runtime,
        "snapshot": _snapshot(snapshot),
        "policy": policy.to_json(),
        "active_reviewers": list(policy.active_reviewers),
        "contract": _contract(),
        "prior_terminal": (
            None
            if prior is None
            else {
                "verdict_sha256": hashlib.sha256(prior_raw).hexdigest(),
                "round": prior.round,
                "gate": prior.gate.status.value,
            }
        ),
        "max_rounds": MAX_ROUNDS,
    }
    binding["binding_sha256"] = _digest(binding)
    return binding


def preview(
    cwd: Path,
    *,
    base: str,
    runtime: str,
    now: Callable[[], str] = utc_now,
) -> dict[str, object]:
    root = repository_root(cwd)
    preflight_review_directory(root)
    check_ignored(root)
    with locked_review(root, create=True) as review_fd:
        _reject_successor_transition_locked(review_fd)
        return _binding_locked(root, review_fd, base=base, runtime=runtime, now=now)


def _remote_main_oid(repository: str) -> str:
    # capture_snapshot already validates the canonical GitHub repository.
    try:
        result = subprocess.run(
            ["/usr/bin/gh", "api", "--hostname", "github.com",
             f"repos/{repository}/git/ref/heads/main", "--jq", ".object.sha"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_BASE_UNVERIFIED") from None
    if not re.fullmatch(rb"[0-9a-f]{40}\n", result.stdout):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_BASE_UNVERIFIED")
    return result.stdout[:-1].decode("ascii")


def _verify_current_main(snapshot: m.Snapshot) -> None:
    if snapshot.base_ref != "main" or _remote_main_oid(snapshot.repository) != snapshot.base_sha:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_BASE_UNVERIFIED")


def _main_advance(
    root: Path, old: dict, snapshot: m.Snapshot, reserved_head: str, prior_policy: dict,
) -> dict:
    from .policy import CONFIG_NAME

    before, after = old["base_sha"], snapshot.base_sha
    if (
        snapshot.base_ref != "main"
        or not isinstance(before, str) or not _SHA1.fullmatch(before)
        or old.get("merge_base_sha") != before
        or snapshot.merge_base_sha != after
        or _git(root, "merge-base", "--all", before, after) != before
        or _git(root, "merge-base", "--all", before, reserved_head) != before
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_BINDING_CHANGED")
    _verify_current_main(snapshot)
    parents = _git(root, "show", "-s", "--format=%P", snapshot.head_sha).split()
    if (
        len(parents) != 2 or parents[1] != after or parents[0] == reserved_head
        or _git(root, "merge-base", "--all", parents[0], after) != before
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_INTEGRATION_UNVERIFIED")
    fix_head = parents[0]
    paths = _commit_paths(root, before, after)
    # Compare every changed path, before/after blob or gitlink OID, and mode.
    delta = ("diff-tree", "-r", "--raw", "-z", "--no-abbrev", "--no-renames",
             "--no-commit-id", "--ignore-submodules=none")
    original_delta = _git_bytes(root, *delta, before, fix_head)
    integrated_delta = _git_bytes(root, *delta, after, snapshot.head_sha)
    if paths.intersection(old["initial_paths"]) or original_delta != integrated_delta:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_INTEGRATION_UNVERIFIED")
    return {
        "old_base_sha": before,
        "new_base_sha": after,
        "fix_head_sha": fix_head,
        "integration_head_sha": snapshot.head_sha,
        "integration_parents": parents,
        "fix_main_merge_base_sha": before,
        "delta_arguments": list(delta),
        "fix_delta_sha256": hashlib.sha256(original_delta).hexdigest(),
        "integration_delta_sha256": hashlib.sha256(integrated_delta).hexdigest(),
        "base_diff_sha256": hashlib.sha256(
            _command_output(root, (*DIFF_ARGUMENTS, f"{before}..{after}"))
        ).hexdigest(),
        "changed_paths": sorted(paths),
        "workflow_paths": sorted(p for p in paths if p.startswith(".github/workflows/")
                                 or p == ".github/workflow-config.yml"),
        "policy_paths": sorted(paths.intersection({CONFIG_NAME})),
        "prior_policy": prior_policy,
        "required_choice": _MAIN_ADVANCE_CHOICE,
    }


def _check_successor_choice(binding: dict, choice: str) -> None:
    if "same_head" in binding:
        allowed = {_SAME_HEAD_CHOICE}
    elif "base_advance" in binding:
        allowed = {_MAIN_ADVANCE_CHOICE}
    else:
        allowed = _SUCCESSOR_CHOICES
    if choice not in allowed:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_CONSENT_REQUIRED")


def _same_head_restart_locked(
    review_fd: int, verdict: m.Verdict, rounds: list, stop_reason: str,
) -> dict[str, object]:
    """Describe a same-commit restart, refusing one that would set aside a known non-pass result."""
    from .attempt_store import retained_answers

    if any(item.get("head_sha") == verdict.head_sha for item in rounds):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED")
    unsealed: list[dict[str, object]] = []
    for name in verdict.policy.active_reviewers:
        slot = verdict.reviewers[name]
        if slot.report is not None:
            # The same conditions that make finalization FAIL or INCONCLUSIVE.
            if any(
                finding.severity in {m.Severity.CRITICAL, m.Severity.HIGH}
                for finding in slot.report.findings
            ) or any(claim.result == "unverified" for claim in slot.report.claims):
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED")
            continue
        # Publication precedes sealing, so an interrupted submission can leave findings on disk.
        if _stored_report_exists(review_fd, verdict.round, name):
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_REPORT_UNSEALED")
        rejected = retained_answers(
            review_fd, round_number=verdict.round, reviewer=m.Reviewer(name),
        )
        if any(_answer_has_open_result(raw) for raw in rejected):
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED")
        decisions = [item for item in verdict.decisions if item.reviewer.value == name]
        # A rebuttal changed nothing, so only this reviewer's answer can close that blocker.
        if any(item.disposition == "rebutted" for item in decisions):
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED")
        unsealed.append({
            "reviewer": name,
            "attempt_count": slot.attempt_count,
            "last_error": slot.last_error,
            "rejected_answers": len(rejected),
            "unconfirmed_fixes": [item.finding_id for item in decisions],
        })
    return {
        "head_sha": verdict.head_sha,
        "stop_reason": stop_reason,
        "unsealed_reviewers": unsealed,
        "required_choice": _SAME_HEAD_CHOICE,
    }


def _answer_has_open_result(raw: bytes) -> bool:
    """Read a rejected answer leniently; one that cannot be read is only counted for disclosure."""
    try:
        value = json.loads(raw[raw.find(b"{"):raw.rfind(b"}") + 1])
    except (ValueError, RecursionError):
        return False
    if not isinstance(value, dict):
        return False
    return any(
        isinstance(item, dict) and str(item.get(field)).strip().upper() in blocking
        for section, field, blocking in (
            ("findings", "severity", {"CRITICAL", "HIGH"}),
            ("claims", "result", {"REFUTED", "UNVERIFIED"}),
        )
        if isinstance(value.get(section), list)
        for item in value[section]
    )


def _stored_report_exists(review_fd: int, round_number: int, reviewer: str) -> bool:
    descriptors: list[int] = []
    parent = review_fd
    try:
        for name in ("inbox", f"round-{round_number}"):
            if not _entry_exists(parent, name.encode()):
                return False
            parent = open_directory(
                parent, name, create=False, code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
            )
            descriptors.append(parent)
        return _entry_exists(parent, f"{reviewer}.json".encode())
    finally:
        for descriptor in descriptors:
            os.close(descriptor)


def _successor_binding_locked(
    root: Path,
    review_fd: int,
    *,
    predecessor_id: str,
    base: str,
    runtime: str,
    now: Callable[[], str],
) -> tuple[dict[str, object], dict[str, object], bytes]:
    if runtime not in _RUNTIMES:
        raise m.SchemaError("RUNTIME_INVALID")
    store_raw = read_named_file(
        review_fd, STORE_NAME, maximum=MAX_STORE_BYTES,
        missing="AUTO_RUN_MISSING", unsafe="AUTO_RUN_FILE_UNSAFE",
        exact_mode=0o600,
    )
    store = _parse_store(store_raw)
    predecessor = _find(store, predecessor_id)
    current = predecessor.get("current")
    rounds = predecessor.get("rounds")
    binding = predecessor.get("binding")
    if (
        predecessor.get("status") != "stopped"
        or predecessor.get("stop_reason") != "INTEGRITY_ERROR"
        or _active_locked(review_fd) is not None
        or not isinstance(current, dict)
        or not isinstance(rounds, list)
        or not isinstance(binding, dict)
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_INELIGIBLE")
    inherited = binding.get("predecessor")
    inherited_consumed = (
        inherited.get("consumed_rounds", 0)
        if isinstance(inherited, dict) else 0
    )
    if type(inherited_consumed) is not int or inherited_consumed < 0:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_STATE_INCONSISTENT")
    consumed = inherited_consumed + len(rounds) + 1
    remaining = MAX_ROUNDS - consumed
    if consumed < 1 or remaining < 1:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_BUDGET_EXHAUSTED")
    verdict_raw = read_named_file(
        review_fd, "verdict.json", maximum=m.MAX_VERDICT_BYTES,
        missing="VERDICT_MISSING", unsafe="VERDICT_FILE_UNSAFE",
        exact_mode=0o600,
    )
    from .verdict_store import _parse_verdict

    verdict = _parse_verdict(verdict_raw)
    if (
        verdict.gate.status is not m.GateStatus.IN_PROGRESS
        or verdict.lifecycle_id != current.get("lifecycle_id")
        or verdict.round != current.get("round")
        or verdict.base_advance != _review_scope(binding)
        or verdict.head_sha != current.get("head_sha")
        or verdict.producer_runtime != runtime
        or verdict.policy is None
        or verdict.policy.to_json() != binding.get("policy")
        or list(verdict.policy.active_reviewers) != binding.get("active_reviewers")
        or verdict.contract.to_json() != binding.get("contract")
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
    snapshot = capture_snapshot(root, base, now=now)
    old_snapshot = binding.get("snapshot")
    if (
        not isinstance(old_snapshot, dict)
        or old_snapshot.get("base_sha") != verdict.snapshot.base_sha
        or old_snapshot.get("base_ref") != verdict.snapshot.base_ref
        or binding.get("repository_root") != os.fspath(root)
        or binding.get("runtime") != runtime
        or old_snapshot.get("repository") != snapshot.repository
        or old_snapshot.get("base_ref") != snapshot.base_ref
        or old_snapshot.get("head_ref") != snapshot.head_ref
        or old_snapshot.get("initial_paths") != list(snapshot.initial_paths)
        or binding.get("contract") != _contract()
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_BINDING_CHANGED")
    same_head = None
    if snapshot.head_sha == current.get("head_sha"):
        same_head = _same_head_restart_locked(
            review_fd, verdict, rounds, predecessor["stop_reason"],
        )
    from .policy import resolve_policy

    policy = resolve_policy(root, snapshot, runtime=runtime, request=_intensity_request())
    advance = binding.get("base_advance")
    fix_head = snapshot.head_sha
    if old_snapshot.get("base_sha") != snapshot.base_sha:
        if advance is not None:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_BASE_ADVANCE_PENDING")
        advance = _main_advance(root, old_snapshot, snapshot, current["head_sha"], binding["policy"])
        fix_head = advance["fix_head_sha"]
        if not set(binding["active_reviewers"]).issubset(policy.active_reviewers):
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_POLICY_CHANGED")
    elif (
        policy.to_json() != binding.get("policy")
        or list(policy.active_reviewers) != binding.get("active_reviewers")
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_POLICY_CHANGED")
    elif advance is not None:
        _verify_current_main(snapshot)
    commits = _git(
        root, "rev-list", "--reverse", "--ancestry-path",
        f"{current['head_sha']}..{fix_head}",
    ).splitlines()
    commits = _verify_fix_commits(
        root,
        prior_head=str(current["head_sha"]),
        target_head=fix_head,
        fix_commits=commits,
        allowed_paths=old_snapshot["initial_paths"],
    )
    entries = _successor_entries(review_fd)
    retained = _retained_auto_archive(review_fd)
    allowed_names = {run["id"].encode().hex() for run in store["runs"]}
    if retained and any(item["name"] not in allowed_names for item in retained["entries"]):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
    _validate_predecessor_archives_locked(
        review_fd, store, predecessor_id, review_fd, root=root,
    )
    evidence_sha256 = _digest({"entries": entries, "retained_auto_archive": retained})
    result: dict[str, object] = {
        "repository_root": os.fspath(root),
        "runtime": runtime,
        "snapshot": _snapshot(snapshot),
        "policy": policy.to_json(),
        "active_reviewers": list(policy.active_reviewers),
        "contract": _contract(),
        "prior_terminal": None,
        "max_rounds": remaining,
        "predecessor": {
            "id": predecessor_id,
            "store_sha256": hashlib.sha256(store_raw).hexdigest(),
            "verdict_sha256": hashlib.sha256(verdict_raw).hexdigest(),
            "reserved_round": current["round"],
            "completed_rounds": len(rounds),
            "consumed_rounds": consumed,
            "fix_commits": commits,
            "canonical_evidence_sha256": evidence_sha256,
        },
    }
    if advance is not None:
        result["base_advance"] = advance
    if same_head is not None:
        result["same_head"] = same_head
    result["binding_sha256"] = _digest(result)
    return result, store, store_raw


def _successor_manifest_directory(
    review_fd: int, predecessor_id: str, *, create: bool,
) -> int:
    archive_fd = predecessor_fd = -1
    try:
        archive_fd = open_directory(
            review_fd, _SUCCESSOR_ARCHIVE, create=create,
            code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
        )
        predecessor_fd = open_directory(
            archive_fd, predecessor_id, create=create,
            code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
        )
        return predecessor_fd
    finally:
        if archive_fd >= 0:
            os.close(archive_fd)


def _read_successor_manifest(
    review_fd: int, predecessor_id: str, *, missing_ok: bool,
) -> dict[str, object] | None:
    directory_fd = -1
    try:
        if missing_ok and not _successor_predecessor_exists(review_fd, predecessor_id):
            return None
        directory_fd = _successor_manifest_directory(
            review_fd, predecessor_id, create=False
        )
        raw = read_named_file(
            directory_fd, "manifest.json", maximum=MAX_SUCCESSOR_MANIFEST_BYTES,
            missing="AUTO_RUN_SUCCESSOR_MANIFEST_MISSING",
            unsafe="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE", exact_mode=0o600,
        )
        return _parse_successor_manifest(raw, predecessor_id, directory_fd)
    finally:
        if directory_fd >= 0:
            os.close(directory_fd)


def _parse_successor_manifest(raw: bytes, predecessor_id: str, directory_fd: int) -> dict[str, object]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_MANIFEST_INVALID") from None
    if (
        not isinstance(value, dict)
        or set(value) != {
            "schema", "predecessor_id", "binding_sha256", "entries",
            "retained_auto_archive", "successor",
        }
        or value.get("schema") != 1
        or value.get("predecessor_id") != predecessor_id
        or not isinstance(value.get("entries"), list)
        or len(value["entries"]) > _TREE_ENTRY_LIMIT
        or not isinstance(value.get("successor"), dict)
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_MANIFEST_INVALID")
    _validate_successor_approval_manifest(value)
    # Old manifests can have a valid digest but omit an inherited review obligation.
    binding = value["successor"]["binding"]
    store_raw = read_named_file(
        directory_fd, "auto-runs.json", maximum=MAX_STORE_BYTES,
        missing="AUTO_RUN_SUCCESSOR_MANIFEST_MISSING",
        unsafe="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE", exact_mode=0o600,
    )
    if hashlib.sha256(store_raw).hexdigest() != binding["predecessor"].get("store_sha256"):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
    parent = _find(_parse_store(store_raw), predecessor_id)
    if not isinstance(parent.get("binding"), dict):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
    inherited = parent["binding"].get("base_advance")
    if inherited is not None and (
        not isinstance(inherited, dict)
        or binding.get("base_advance") != inherited
        or not isinstance(binding.get("snapshot"), dict)
        or binding["snapshot"].get("base_sha") != inherited.get("new_base_sha")
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_BASE_ADVANCE_PENDING")
    return value


def _validate_successor_approval_manifest(manifest: dict[str, object]) -> None:
    successor = manifest.get("successor")
    binding = successor.get("binding") if isinstance(successor, dict) else None
    predecessor = binding.get("predecessor") if isinstance(binding, dict) else None
    approval_evidence = _digest({
        "entries": manifest.get("entries"),
        "retained_auto_archive": manifest.get("retained_auto_archive"),
    })
    binding_payload = dict(binding) if isinstance(binding, dict) else {}
    claimed_binding_sha256 = binding_payload.pop("binding_sha256", None)
    if (
        not isinstance(predecessor, dict)
        or predecessor.get("canonical_evidence_sha256") != approval_evidence
        or _digest(binding_payload) != claimed_binding_sha256
        or successor.get("binding_sha256") != claimed_binding_sha256
        or manifest.get("binding_sha256") != claimed_binding_sha256
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")


def _successor_staging_name(predecessor_id: str) -> str:
    return f".{predecessor_id}.staging"


def _staged_successor_manifest(
    review_fd: int, predecessor_id: str,
) -> dict[str, object] | None:
    archive_fd = staging_fd = -1
    try:
        try:
            archive_fd = open_directory(
                review_fd, _SUCCESSOR_ARCHIVE, create=False,
                code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
            )
        except m.SchemaError as error:
            try:
                os.stat(_SUCCESSOR_ARCHIVE, dir_fd=review_fd, follow_symlinks=False)
            except FileNotFoundError:
                return None
            except OSError:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
            raise error
        try:
            staging_fd = open_directory(
                archive_fd, _successor_staging_name(predecessor_id), create=False,
                code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
            )
        except m.SchemaError as error:
            try:
                os.stat(
                    _successor_staging_name(predecessor_id), dir_fd=archive_fd,
                    follow_symlinks=False,
                )
            except FileNotFoundError:
                return None
            except OSError:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
            raise error
        try:
            raw = read_named_file(
                staging_fd, "manifest.json", maximum=MAX_SUCCESSOR_MANIFEST_BYTES,
                missing="AUTO_RUN_SUCCESSOR_MANIFEST_MISSING",
                unsafe="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE", exact_mode=0o600,
            )
        except m.SchemaError as error:
            if error.code == "AUTO_RUN_SUCCESSOR_MANIFEST_MISSING":
                return None
            raise
        return _parse_successor_manifest(raw, predecessor_id, staging_fd)
    finally:
        for descriptor in (staging_fd, archive_fd):
            if descriptor >= 0:
                os.close(descriptor)


def _publish_successor_manifest(
    review_fd: int,
    predecessor_id: str,
    *,
    store_raw: bytes,
    manifest: dict[str, object],
    transition_hook: Callable[[str], None],
) -> None:
    archive_fd = staging_fd = -1
    staging_name = _successor_staging_name(predecessor_id)
    _validate_successor_approval_manifest(manifest)
    manifest_raw = _canonical(manifest)
    if len(manifest_raw) > MAX_SUCCESSOR_MANIFEST_BYTES:
        raise m.SchemaError("AUTO_RUN_ARCHIVE_UNSAFE")
    try:
        archive_fd = open_directory(
            review_fd, _SUCCESSOR_ARCHIVE, create=True,
            code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
        )
        if _entry_exists(archive_fd, os.fsencode(predecessor_id)):
            if _entry_exists(archive_fd, os.fsencode(staging_name)):
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
            return
        staging_fd = open_directory(
            archive_fd, staging_name, create=True,
            code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
        )
        transition_hook("stage-created")
        _archive_create(staging_fd, "auto-runs.json", store_raw, MAX_STORE_BYTES)
        transition_hook("stage-store")
        _archive_create(
            staging_fd, "manifest.json", manifest_raw, MAX_SUCCESSOR_MANIFEST_BYTES,
        )
        transition_hook("stage-manifest")
        os.fsync(staging_fd)
        try:
            os.rename(
                staging_name, predecessor_id,
                src_dir_fd=archive_fd, dst_dir_fd=archive_fd,
            )
        except OSError:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
        os.fsync(archive_fd)
        transition_hook("prepared")
    finally:
        for descriptor in (staging_fd, archive_fd):
            if descriptor >= 0:
                os.close(descriptor)


def _successor_predecessor_exists(review_fd: int, predecessor_id: str) -> bool:
    archive_fd = -1
    try:
        try:
            info = os.stat(
                _SUCCESSOR_ARCHIVE, dir_fd=review_fd, follow_symlinks=False
            )
        except FileNotFoundError:
            return False
        except OSError:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
        archive_fd = open_directory(
            review_fd, _SUCCESSOR_ARCHIVE, create=False,
            code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
        )
        try:
            child = os.stat(predecessor_id, dir_fd=archive_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        except OSError:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
        if not stat.S_ISDIR(child.st_mode) or child.st_uid != os.geteuid() or child.st_mode & 0o077:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
        return True
    finally:
        if archive_fd >= 0:
            os.close(archive_fd)


def _successor_transition_pending_locked(review_fd: int) -> bool:
    try:
        info = os.stat(
            _SUCCESSOR_ARCHIVE, dir_fd=review_fd, follow_symlinks=False
        )
    except FileNotFoundError:
        return False
    except OSError:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
    store = _read_store_locked(review_fd, missing_ok=False)
    active = _active_locked(review_fd)
    archive_fd = open_directory(
        review_fd, _SUCCESSOR_ARCHIVE, create=False,
        code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
    )
    try:
        found = False
        for entry in os.scandir(archive_fd):
            found = True
            raw = os.fsencode(entry.name)
            if entry.name.startswith(".") and entry.name.endswith(".staging"):
                middle = entry.name[1:-8]
                if _RUN_ID.fullmatch(middle) is None:
                    raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
                staging_fd = open_directory(
                    archive_fd, entry.name, create=False,
                    code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
                )
                os.close(staging_fd)
                return True
            if _RUN_ID.fullmatch(os.fsdecode(raw)) is None:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
            child_fd = open_directory(
                archive_fd, entry.name, create=False,
                code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
            )
            try:
                manifest = read_named_file(
                    child_fd, "manifest.json", maximum=MAX_SUCCESSOR_MANIFEST_BYTES,
                    missing="AUTO_RUN_SUCCESSOR_MANIFEST_MISSING",
                    unsafe="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE", exact_mode=0o600,
                )
                value = json.loads(manifest)
                successor = value.get("successor") if isinstance(value, dict) else None
                successor_id = successor.get("id") if isinstance(successor, dict) else None
                if not isinstance(successor_id, str):
                    raise m.SchemaError("AUTO_RUN_SUCCESSOR_MANIFEST_INVALID")
                matches = [run for run in store["runs"] if run.get("id") == successor_id]
                if len(matches) > 1:
                    raise m.SchemaError("AUTO_RUN_SUCCESSOR_STATE_INCONSISTENT")
                if not matches or (
                    active != successor_id and matches[0].get("status") != "stopped"
                ):
                    return True
            except (ValueError, TypeError, RecursionError):
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_MANIFEST_INVALID") from None
            finally:
                os.close(child_fd)
        return not found
    finally:
        os.close(archive_fd)


def _reject_successor_transition_locked(review_fd: int) -> None:
    if _successor_transition_pending_locked(review_fd):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_PENDING")


def _validate_successor_target(
    root: Path,
    run: dict[str, object],
    *,
    base: str,
    runtime: str,
    now: Callable[[], str],
) -> None:
    binding = run.get("binding")
    if (
        not isinstance(binding, dict)
        or binding.get("runtime") != runtime
        or binding.get("repository_root") != os.fspath(root)
        or binding.get("contract") != _contract()
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_BINDING_CHANGED")
    snapshot = capture_snapshot(root, base, now=now)
    if "base_advance" in binding:
        _verify_current_main(snapshot)
    if binding.get("snapshot") != _snapshot(snapshot):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_BINDING_CHANGED")
    from .policy import resolve_policy

    policy = resolve_policy(root, snapshot, runtime=runtime, request=_intensity_request())
    if (
        binding.get("policy") != policy.to_json()
        or binding.get("active_reviewers") != list(policy.active_reviewers)
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_POLICY_CHANGED")


def successor_preview(
    cwd: Path,
    *,
    predecessor_id: str,
    base: str,
    runtime: str,
    now: Callable[[], str] = utc_now,
) -> dict[str, object]:
    root = repository_root(cwd)
    preflight_review_directory(root)
    check_ignored(root)
    with locked_review(root, create=False) as review_fd:
        manifest = _read_successor_manifest(
            review_fd, predecessor_id, missing_ok=True
        )
        if manifest is not None:
            run = manifest["successor"]
            _validate_successor_target(
                root, run, base=base, runtime=runtime, now=now
            )
            return json.loads(json.dumps(run["binding"]))
        binding, _store, _raw = _successor_binding_locked(
            root, review_fd, predecessor_id=predecessor_id,
            base=base, runtime=runtime, now=now,
        )
        return binding


def _successor_entries(review_fd: int) -> list[dict[str, object]]:
    excluded = {
        b"lock", os.fsencode(STORE_NAME), b"auto-run-archive",
        os.fsencode(_SUCCESSOR_ARCHIVE),
    }
    try:
        names = sorted(
            (os.fsencode(entry.name) for entry in os.scandir(review_fd)),
        )
    except OSError:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
    entries = []
    for name in names:
        if name in excluded:
            continue
        entries.append({"name": name.hex(), "record": _entry_digest(review_fd, name)})
    if not entries or len(entries) > _TREE_ENTRY_LIMIT:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
    if os.fsencode("verdict.json").hex() not in {
        item["name"] for item in entries
    }:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
    return entries


def _retained_auto_archive(review_fd: int) -> dict[str, object] | None:
    try:
        info = os.stat(b"auto-run-archive", dir_fd=review_fd, follow_symlinks=False)
    except m.SchemaError as error:
        raise error
    except FileNotFoundError:
        return None
    except OSError:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
    archive_fd = open_directory(
        review_fd, "auto-run-archive", create=False,
        code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
    )
    try:
        entries = []
        for entry in sorted(os.scandir(archive_fd), key=lambda item: os.fsencode(item.name)):
            raw = os.fsencode(entry.name)
            if _RUN_ID.fullmatch(os.fsdecode(raw)) is None:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
            entries.append({"name": raw.hex(), "record": _entry_digest(archive_fd, raw)})
        return {"kind": "run-directories", "entries": entries}
    finally:
        os.close(archive_fd)


def _validate_retained_auto_archive(
    review_fd: int,
    retained: object,
    *,
    allowed_run_ids: set[str],
) -> None:
    current = _retained_auto_archive(review_fd)
    if retained is None:
        recorded: dict[str, object] = {}
    elif (
        isinstance(retained, dict)
        and retained.get("kind") == "run-directories"
        and isinstance(retained.get("entries"), list)
    ):
        recorded = {}
        for item in retained["entries"]:
            if (
                not isinstance(item, dict)
                or set(item) != {"name", "record"}
                or not isinstance(item.get("name"), str)
                or item["name"] in recorded
            ):
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_MANIFEST_INVALID")
            recorded[item["name"]] = item["record"]
    else:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_MANIFEST_INVALID")
    current_entries = [] if current is None else current["entries"]
    actual = {item["name"]: item["record"] for item in current_entries}
    for name, record in recorded.items():
        if actual.get(name) != record:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
    extras = set(actual) - set(recorded)
    try:
        extra_ids = {bytes.fromhex(name).decode("utf-8", "strict") for name in extras}
    except (ValueError, UnicodeError):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None
    if not extra_ids.issubset(allowed_run_ids):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")


def _entry_exists(parent_fd: int, name: bytes) -> bool:
    try:
        os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE") from None


def _finish_successor_archive(
    review_fd: int,
    predecessor_id: str,
    manifest: dict[str, object],
    *,
    transition_hook: Callable[[str], None],
) -> None:
    predecessor_fd = canonical_fd = -1
    try:
        predecessor_fd = _successor_manifest_directory(
            review_fd, predecessor_id, create=False
        )
        canonical_fd = open_directory(
            predecessor_fd, "canonical", create=True,
            code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
        )
        retained = manifest.get("retained_auto_archive")
        if retained != _retained_auto_archive(review_fd):
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
        for item in manifest["entries"]:
            if (
                not isinstance(item, dict)
                or set(item) != {"name", "record"}
                or not isinstance(item.get("name"), str)
                or not isinstance(item.get("record"), dict)
            ):
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_MANIFEST_INVALID")
            try:
                name = bytes.fromhex(item["name"])
            except ValueError:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_MANIFEST_INVALID") from None
            source_exists = _entry_exists(review_fd, name)
            archive_exists = _entry_exists(canonical_fd, name)
            if source_exists == archive_exists:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE")
            if source_exists:
                if _entry_digest(review_fd, name) != item["record"]:
                    raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
                try:
                    os.rename(
                        name, name, src_dir_fd=review_fd, dst_dir_fd=canonical_fd
                    )
                except OSError:
                    raise m.SchemaError(
                        "AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE"
                    ) from None
                os.fsync(review_fd)
                os.fsync(canonical_fd)
                transition_hook("entry")
            if _entry_digest(canonical_fd, name) != item["record"]:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
        transition_hook("archived")
    finally:
        for descriptor in (canonical_fd, predecessor_fd):
            if descriptor >= 0:
                os.close(descriptor)


def record_successor_grant(
    cwd: Path,
    *,
    predecessor_id: str,
    base: str,
    runtime: str,
    expected_binding_sha256: str,
    choice: str,
    reason: str,
    channel: str,
    now: Callable[[], str] = utc_now,
    token_hex: Callable[[int], str] = secrets.token_hex,
    transition_hook: Callable[[str], None] = lambda _phase: None,
) -> dict[str, object]:
    from .policy import MAX_REASON_BYTES, _bounded_text

    if choice not in _SUCCESSOR_CHOICES | {_MAIN_ADVANCE_CHOICE, _SAME_HEAD_CHOICE}:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_CONSENT_REQUIRED")
    if channel not in _CHANNELS:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_GRANT_INVALID")
    if _SHA256.fullmatch(str(expected_binding_sha256)) is None:
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_GRANT_INVALID")
    reason = _bounded_text(reason, MAX_REASON_BYTES, "AUTO_RUN_SUCCESSOR_GRANT_INVALID")
    root = repository_root(cwd)
    preflight_review_directory(root)
    check_ignored(root)
    with locked_review(root, create=False) as review_fd:
        manifest = _read_successor_manifest(
            review_fd, predecessor_id, missing_ok=True
        )
        staged = None if manifest is not None else _staged_successor_manifest(
            review_fd, predecessor_id
        )
        if staged is not None:
            manifest = staged
        if manifest is None:
            binding, predecessor_store, store_raw = _successor_binding_locked(
                root, review_fd, predecessor_id=predecessor_id,
                base=base, runtime=runtime, now=now,
            )
            if binding["binding_sha256"] != expected_binding_sha256:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_BINDING_CHANGED")
            entries = _successor_entries(review_fd)
            retained = _retained_auto_archive(review_fd)
            if binding["predecessor"].get("canonical_evidence_sha256") != _digest({
                "entries": entries,
                "retained_auto_archive": retained,
            }):
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
            try:
                identifier = token_hex(16)
            except Exception:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_GRANT_INVALID") from None
            if not isinstance(identifier, str) or _RUN_ID.fullmatch(identifier) is None:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_GRANT_INVALID")
            predecessor = binding["predecessor"]
            successor = {
                "id": identifier,
                "schema": 1,
                "status": "granted",
                "binding": binding,
                "binding_sha256": binding["binding_sha256"],
                "max_rounds": binding["max_rounds"],
                "rounds": [],
                "current": None,
                "cumulative_elapsed_ms": 0,
                "stop_reason": None,
                "reason": reason,
                "channel": channel,
                "created_at": now(),
                "updated_at": now(),
                "successor": {
                    "predecessor_id": predecessor_id,
                    "predecessor_store_sha256": predecessor["store_sha256"],
                    "predecessor_verdict_sha256": predecessor["verdict_sha256"],
                    "consumed_rounds": predecessor["consumed_rounds"],
                    "archive": f"{_SUCCESSOR_ARCHIVE}/{predecessor_id}",
                },
            }
            manifest = {
                "schema": 1,
                "predecessor_id": predecessor_id,
                "binding_sha256": expected_binding_sha256,
                "entries": entries,
                "retained_auto_archive": retained,
                "successor": successor,
            }
        else:
            successor = manifest["successor"]
            if (
                manifest.get("binding_sha256") != expected_binding_sha256
                or successor.get("reason") != reason
                or successor.get("channel") != channel
            ):
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_STATE_INCONSISTENT")
            _validate_successor_target(
                root, successor, base=base, runtime=runtime, now=now
            )
            predecessor_fd = -1
            try:
                if staged is not None:
                    archive_fd = open_directory(
                        review_fd, _SUCCESSOR_ARCHIVE, create=False,
                        code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
                    )
                    try:
                        predecessor_fd = open_directory(
                            archive_fd, _successor_staging_name(predecessor_id),
                            create=False, code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
                        )
                    finally:
                        os.close(archive_fd)
                else:
                    predecessor_fd = _successor_manifest_directory(
                        review_fd, predecessor_id, create=False
                    )
                store_raw = read_named_file(
                    predecessor_fd, "auto-runs.json", maximum=MAX_STORE_BYTES,
                    missing="AUTO_RUN_SUCCESSOR_MANIFEST_MISSING",
                    unsafe="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE", exact_mode=0o600,
                )
            finally:
                os.close(predecessor_fd)
            predecessor_store = _parse_store(store_raw)
        _check_successor_choice(successor["binding"], choice)
        current_store = _read_store_locked(review_fd, missing_ok=False)
        matches = [
            run for run in current_store["runs"]
            if run.get("id") == successor["id"]
        ]
        if not matches:
            if current_store != predecessor_store:
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_STATE_INCONSISTENT")
            if len(current_store["runs"]) >= 64:
                raise m.SchemaError("AUTO_RUN_STORE_FULL")
            next_store = {**current_store, "runs": [*current_store["runs"], successor]}
            # Check the serialized size before publishing any successor evidence.
            _store_bytes(next_store)
        elif len(matches) != 1 or matches[0] != successor:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_STATE_INCONSISTENT")
        _publish_successor_manifest(
            review_fd, predecessor_id, store_raw=store_raw, manifest=manifest,
            transition_hook=transition_hook,
        )
        _finish_successor_archive(
            review_fd, predecessor_id, manifest,
            transition_hook=transition_hook,
        )
        if _read_store_locked(review_fd, missing_ok=False) != current_store:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_STATE_INCONSISTENT")
        if not matches:
            _write_store_locked(review_fd, next_store)
        transition_hook("stored")
        active = _active_locked(review_fd)
        if active is None:
            _write_active_locked(review_fd, str(successor["id"]))
        elif active != successor["id"]:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_STATE_INCONSISTENT")
        transition_hook("activated")
        return json.loads(json.dumps(successor))


def _empty_store() -> dict[str, object]:
    return {"schema": 1, "runs": []}


def _parse_store(raw: bytes) -> dict[str, object]:
    try:
        value = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        raise m.SchemaError("AUTO_RUN_INVALID") from None
    if (
        not isinstance(value, dict)
        or set(value) != {"schema", "runs"}
        or value.get("schema") != 1
        or not isinstance(value.get("runs"), list)
        or len(value["runs"]) > 64
    ):
        raise m.SchemaError("AUTO_RUN_INVALID")
    for run in value["runs"]:
        if not isinstance(run, dict) or _RUN_ID.fullmatch(str(run.get("id", ""))) is None:
            raise m.SchemaError("AUTO_RUN_INVALID")
    return value


def _read_store_locked(review_fd: int, *, missing_ok: bool) -> dict[str, object]:
    try:
        raw = read_named_file(
            review_fd,
            STORE_NAME,
            maximum=MAX_STORE_BYTES,
            missing="AUTO_RUN_MISSING",
            unsafe="AUTO_RUN_FILE_UNSAFE",
            exact_mode=0o600,
        )
    except m.SchemaError as error:
        if missing_ok and error.code == "AUTO_RUN_MISSING":
            return _empty_store()
        raise
    return _parse_store(raw)


def _store_bytes(store: dict[str, object]) -> bytes:
    raw = json.dumps(store, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_STORE_BYTES:
        raise m.SchemaError("AUTO_RUN_TOO_LARGE")
    return raw


def _write_store_locked(review_fd: int, store: dict[str, object]) -> None:
    atomic_replace_bytes(
        review_fd,
        STORE_NAME,
        _store_bytes(store),
        maximum=MAX_STORE_BYTES,
        too_large="AUTO_RUN_TOO_LARGE",
        unsafe="AUTO_RUN_FILE_UNSAFE",
        exact_mode=0o600,
        write_failed="AUTO_RUN_FILE_UNSAFE",
    )


def _write_active_locked(review_fd: int, auto_run_id: str) -> None:
    atomic_replace_bytes(
        review_fd,
        ACTIVE_NAME,
        _canonical({"schema": 1, "id": auto_run_id}),
        maximum=1024,
        too_large="AUTO_RUN_FILE_UNSAFE",
        unsafe="AUTO_RUN_FILE_UNSAFE",
        exact_mode=0o600,
        write_failed="AUTO_RUN_FILE_UNSAFE",
    )


def _active_locked(review_fd: int) -> str | None:
    try:
        raw = read_named_file(
            review_fd,
            ACTIVE_NAME,
            maximum=1024,
            missing="AUTO_RUN_MISSING",
            unsafe="AUTO_RUN_FILE_UNSAFE",
            exact_mode=0o600,
        )
    except m.SchemaError as error:
        if error.code == "AUTO_RUN_MISSING":
            return None
        raise
    try:
        value = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        raise m.SchemaError("AUTO_RUN_INVALID") from None
    if (
        not isinstance(value, dict)
        or set(value) != {"schema", "id"}
        or value.get("schema") != 1
        or not isinstance(value.get("id"), str)
        or _RUN_ID.fullmatch(value["id"]) is None
    ):
        raise m.SchemaError("AUTO_RUN_INVALID")
    return value["id"]


def _remove_active_locked(review_fd: int, auto_run_id: str) -> None:
    active = _active_locked(review_fd)
    if active is None:
        return
    if active != auto_run_id:
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    try:
        os.unlink(ACTIVE_NAME, dir_fd=review_fd)
        os.fsync(review_fd)
    except OSError:
        raise m.SchemaError("AUTO_RUN_FILE_UNSAFE") from None


def ensure_manual_allowed_locked(review_fd: int) -> None:
    """An active chain cannot be bypassed through legacy one-shot authority."""
    _reject_successor_transition_locked(review_fd)
    if _active_locked(review_fd) is not None:
        raise m.SchemaError("AUTO_RUN_ID_REQUIRED")
    store = _read_store_locked(review_fd, missing_ok=True)
    if any(run.get("status") != "stopped" for run in store["runs"]):
        raise m.SchemaError("AUTO_RUN_ID_REQUIRED")


def _archive_round_directory(
    review_fd: int, run_id: str, round_number: int, *, create: bool = True,
) -> int:
    archive_fd = run_fd = -1
    try:
        archive_fd = open_directory(
            review_fd,
            "auto-run-archive",
            create=create,
            code="AUTO_RUN_ARCHIVE_UNSAFE",
        )
        run_fd = open_directory(
            archive_fd,
            run_id,
            create=create,
            code="AUTO_RUN_ARCHIVE_UNSAFE",
        )
        return open_directory(
            run_fd,
            f"round-{round_number}",
            create=create,
            code="AUTO_RUN_ARCHIVE_UNSAFE",
        )
    finally:
        for descriptor in (run_fd, archive_fd):
            if descriptor >= 0:
                os.close(descriptor)


def _archive_create(directory: int, name: str, raw: bytes, maximum: int) -> str:
    try:
        return atomic_create_bytes(
            directory,
            name,
            raw,
            maximum=maximum,
            exists="AUTO_RUN_ARCHIVE_EXISTS",
            unsafe="AUTO_RUN_ARCHIVE_UNSAFE",
            exact_mode=0o600,
            write_failed="AUTO_RUN_ARCHIVE_UNSAFE",
        )
    except m.SchemaError as error:
        if error.code != "AUTO_RUN_ARCHIVE_EXISTS":
            raise
    # A failed store replacement can leave a complete, authentic publication.
    # Adopt only identical private bytes, without replacing or deleting evidence.
    existing = read_named_file(
        directory, name, maximum=maximum, missing="AUTO_RUN_ARCHIVE_UNSAFE",
        unsafe="AUTO_RUN_ARCHIVE_UNSAFE", exact_mode=0o600,
    )
    if existing != raw:
        raise m.SchemaError("AUTO_RUN_ARCHIVE_EXISTS")
    return hashlib.sha256(existing).hexdigest()


def _validate_successor_lineage_locked(
    review_fd: int, run: dict[str, object],
) -> None:
    successor = run.get("successor")
    if successor is None:
        return
    binding = run.get("binding")
    if not isinstance(successor, dict) or not isinstance(binding, dict):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_STATE_INCONSISTENT")
    predecessor = binding.get("predecessor")
    predecessor_id = successor.get("predecessor_id")
    if (
        not isinstance(predecessor, dict)
        or not isinstance(predecessor_id, str)
        or predecessor.get("id") != predecessor_id
        or successor.get("predecessor_store_sha256") != predecessor.get("store_sha256")
        or successor.get("predecessor_verdict_sha256") != predecessor.get("verdict_sha256")
        or successor.get("consumed_rounds") != predecessor.get("consumed_rounds")
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_STATE_INCONSISTENT")
    manifest = _read_successor_manifest(review_fd, predecessor_id, missing_ok=False)
    seed = manifest["successor"]
    for key in (
        "id", "schema", "binding", "binding_sha256", "max_rounds", "reason",
        "channel", "created_at", "successor",
    ):
        if seed.get(key) != run.get(key):
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_STATE_INCONSISTENT")
    live_store = _read_store_locked(review_fd, missing_ok=False)
    _validate_retained_auto_archive(
        review_fd,
        manifest["retained_auto_archive"],
        allowed_run_ids={str(item.get("id")) for item in live_store["runs"]},
    )
    directory_fd = canonical_fd = -1
    try:
        directory_fd = _successor_manifest_directory(
            review_fd, predecessor_id, create=False
        )
        store_raw = read_named_file(
            directory_fd, "auto-runs.json", maximum=MAX_STORE_BYTES,
            missing="AUTO_RUN_SUCCESSOR_MANIFEST_MISSING",
            unsafe="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE", exact_mode=0o600,
        )
        if hashlib.sha256(store_raw).hexdigest() != predecessor.get("store_sha256"):
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
        predecessor_store = _parse_store(store_raw)
        old_run = _find(predecessor_store, predecessor_id)
        if old_run.get("status") != "stopped" or old_run.get("stop_reason") != "INTEGRITY_ERROR":
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
        canonical_fd = open_directory(
            directory_fd, "canonical", create=False,
            code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
        )
        actual_names = sorted(os.fsencode(entry.name).hex() for entry in os.scandir(canonical_fd))
        expected_names = sorted(item.get("name") for item in manifest["entries"])
        if actual_names != expected_names:
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
        for item in manifest["entries"]:
            try:
                name = bytes.fromhex(item["name"])
            except (KeyError, TypeError, ValueError):
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_MANIFEST_INVALID") from None
            if _entry_digest(canonical_fd, name) != item.get("record"):
                raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
        verdict = next(
            (item for item in manifest["entries"] if item.get("name") == b"verdict.json".hex()),
            None,
        )
        if not isinstance(verdict, dict) or verdict.get("record", {}).get("sha256") != predecessor.get("verdict_sha256"):
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
        _validate_predecessor_archives_locked(
            review_fd, predecessor_store, predecessor_id, canonical_fd,
        )
    finally:
        for descriptor in (canonical_fd, directory_fd):
            if descriptor >= 0:
                os.close(descriptor)


def _validate_predecessor_archives_locked(
    review_fd: int, store: dict, predecessor_id: str, canonical_fd: int,
    *, root: Path | None = None,
) -> None:
    archived_ids = {
        item["successor"].get("predecessor_id") for item in store["runs"]
        if isinstance(item.get("successor"), dict)
    }
    for old in store["runs"]:
        binding = old.get("binding")
        reviewers = binding.get("active_reviewers") if isinstance(binding, dict) else None
        if not isinstance(reviewers, list):
            raise m.SchemaError("AUTO_RUN_SUCCESSOR_STATE_INCONSISTENT")
        archived_fd = -1
        source_fd = None
        try:
            if old["id"] == predecessor_id:
                source_fd = canonical_fd
            elif old.get("current") and old["id"] in archived_ids:
                parent_fd = _successor_manifest_directory(review_fd, old["id"], create=False)
                try:
                    archived_fd = open_directory(
                        parent_fd, "canonical", create=False, code="AUTO_RUN_SUCCESSOR_ARCHIVE_UNSAFE",
                    )
                finally:
                    os.close(parent_fd)
                source_fd = archived_fd
            _validate_run_archives_locked(
                review_fd, old, reviewers=reviewers, strict_shape=True,
                canonical_fd=source_fd, root=root if old["id"] == predecessor_id else None,
            )
        finally:
            if archived_fd >= 0:
                os.close(archived_fd)


def _finalization_prefix(
    canonical_fd: int, run: dict, names: set[str], root: Path | None,
) -> dict[str, tuple[str, int]]:
    from .verdict_store import (
        _read_receipted_report, _read_sealed_report, _read_verdict_locked, _terminal_verdict,
    )

    pending = _read_verdict_locked(canonical_fd)
    current = run["current"]
    if (
        run.get("status") != "stopped" or run.get("stop_reason") != "INTEGRITY_ERROR"
        or pending.gate.status is not m.GateStatus.IN_PROGRESS
        or pending.lifecycle_id != current.get("lifecycle_id")
        or pending.head_sha != current.get("head_sha")
        or pending.round != current.get("round")
        or pending.policy is None or pending.policy.to_json() != run["binding"].get("policy")
    ):
        raise m.SchemaError("AUTO_RUN_SUCCESSOR_PREDECESSOR_CHANGED")
    reports = {}
    for key in pending.policy.active_reviewers:
        reviewer = m.Reviewer(key)
        # Only the live predecessor owns the selected evidence at the repository root.
        reports[key] = (
            _read_sealed_report(canonical_fd, pending, reviewer, root=root)
            if root is not None else _read_receipted_report(canonical_fd, pending, reviewer)
        )
    terminal, _ = _terminal_verdict(pending, reports)
    verdict_sha256 = hashlib.sha256(_verdict_raw(terminal)).hexdigest()
    expected = {"verdict.json": (verdict_sha256, m.MAX_VERDICT_BYTES)}
    for key in reports:
        expected[f"{key}.json"] = (pending.reviewers[key].receipt.raw_sha256, m.MAX_REPORT_BYTES)
    # finalize_locked publishes the verdict first, then reports in policy order.
    if names != set(list(expected)[:len(names)]):
        raise m.SchemaError("AUTO_RUN_ARCHIVE_UNSAFE")
    return {name: expected[name] for name in names}


def _validate_run_archive_shape_locked(
    review_fd: int,
    run: dict,
    expected: dict[int, dict[str, tuple[str, int]]],
    canonical_fd: int | None,
    root: Path | None,
) -> None:
    run_id = run["id"]
    archive_fd = run_fd = -1
    try:
        try:
            archive_fd = open_directory(
                review_fd, "auto-run-archive", create=False,
                code="AUTO_RUN_ARCHIVE_UNSAFE",
            )
        except m.SchemaError as error:
            try:
                os.stat("auto-run-archive", dir_fd=review_fd, follow_symlinks=False)
            except FileNotFoundError:
                if expected:
                    raise m.SchemaError("AUTO_RUN_ARCHIVE_UNSAFE") from None
                return
            except OSError:
                raise m.SchemaError("AUTO_RUN_ARCHIVE_UNSAFE") from None
            raise error
        try:
            os.stat(run_id, dir_fd=archive_fd, follow_symlinks=False)
            present = True
        except FileNotFoundError:
            present = False
        except OSError:
            raise m.SchemaError("AUTO_RUN_ARCHIVE_UNSAFE") from None
        if not present and expected:
            raise m.SchemaError("AUTO_RUN_ARCHIVE_UNSAFE")
        if not present:
            return
        run_fd = open_directory(
            archive_fd, run_id, create=False, code="AUTO_RUN_ARCHIVE_UNSAFE",
        )
        round_names = {entry.name for entry in os.scandir(run_fd)}
        if canonical_fd is not None and run.get("current") is not None:
            number = run["current"]["round"]
            name = f"round-{number}"
            if name in round_names:
                partial_fd = open_directory(run_fd, name, create=False, code="AUTO_RUN_ARCHIVE_UNSAFE")
                try:
                    files = {entry.name for entry in os.scandir(partial_fd)}
                    expected[number] = _finalization_prefix(canonical_fd, run, files, root)
                finally:
                    os.close(partial_fd)
            elif not expected and not round_names:
                # mkdir(run) succeeded, mkdir(round) did not.
                _finalization_prefix(canonical_fd, run, set(), root)
        elif not expected:
            raise m.SchemaError("AUTO_RUN_ARCHIVE_UNSAFE")
        if round_names != {f"round-{number}" for number in expected}:
            raise m.SchemaError("AUTO_RUN_ARCHIVE_UNSAFE")
        for number, files in expected.items():
            round_fd = open_directory(
                run_fd, f"round-{number}", create=False,
                code="AUTO_RUN_ARCHIVE_UNSAFE",
            )
            try:
                if sorted(entry.name for entry in os.scandir(round_fd)) != sorted(files):
                    raise m.SchemaError("AUTO_RUN_ARCHIVE_UNSAFE")
            finally:
                os.close(round_fd)
    finally:
        for descriptor in (run_fd, archive_fd):
            if descriptor >= 0:
                os.close(descriptor)


def _validate_run_archives_locked(
    review_fd: int,
    run: dict[str, object],
    *,
    reviewers: Sequence[str],
    strict_shape: bool = False,
    canonical_fd: int | None = None,
    root: Path | None = None,
) -> None:
    """Authenticate the retained history and the current round's decision input."""
    _validate_successor_lineage_locked(review_fd, run)
    expected_reviewers = list(reviewers)
    if (
        any(reviewer not in {"A", "B", "C"} for reviewer in expected_reviewers)
        or len(set(expected_reviewers)) != len(expected_reviewers)
        or run["binding"].get("active_reviewers") != expected_reviewers
    ):
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    current = run.get("current")
    run_limit = run.get("max_rounds")
    if type(run_limit) is not int or not 1 <= run_limit <= MAX_ROUNDS:
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    records = list(run["rounds"])
    if current is not None:
        records.append(current)
    expected: dict[int, dict[str, tuple[str, int]]] = {}
    for number, record in enumerate(records, 1):
        if record.get("round") != number or number > run_limit:
            raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
        if record is not current:
            reports = record.get("report_sha256")
            if (
                not isinstance(reports, dict)
                or set(reports) != set(expected_reviewers)
                or record.get("verdict_archive_sha256") != record.get("verdict_sha256")
            ):
                raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
            files = expected.setdefault(number, {})
            files["verdict.json"] = (record.get("verdict_sha256"), m.MAX_VERDICT_BYTES)
            for reviewer in expected_reviewers:
                files[f"{reviewer}.json"] = (reports[reviewer], m.MAX_REPORT_BYTES)
        if number > 1:
            digest = record.get("decisions_archive_sha256")
            if digest != record.get("decisions_sha256"):
                raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
            expected.setdefault(number - 1, {})["decisions.json"] = (digest, m.MAX_REPORT_BYTES)
    if strict_shape:
        _validate_run_archive_shape_locked(review_fd, run, expected, canonical_fd, root)
    for number, files in expected.items():
        archive_fd = _archive_round_directory(review_fd, run["id"], number, create=False)
        try:
            for name, (digest, maximum) in files.items():
                if not isinstance(digest, str) or _SHA256.fullmatch(digest) is None:
                    raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
                raw = read_named_file(
                    archive_fd, name, maximum=maximum,
                    missing="AUTO_RUN_ARCHIVE_UNSAFE", unsafe="AUTO_RUN_ARCHIVE_UNSAFE",
                    exact_mode=0o600,
                )
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise m.SchemaError("AUTO_RUN_ARCHIVE_UNSAFE")
        finally:
            os.close(archive_fd)


def _find(store: dict[str, object], auto_run_id: str) -> dict[str, object]:
    if not isinstance(auto_run_id, str) or _RUN_ID.fullmatch(auto_run_id) is None:
        raise m.SchemaError("AUTO_RUN_ID_INVALID")
    matches = [run for run in store["runs"] if run.get("id") == auto_run_id]
    if len(matches) != 1:
        raise m.SchemaError("AUTO_RUN_MISSING")
    return matches[0]


def initial_request_locked(
    review_fd: int,
    *,
    auto_run_id: str,
    snapshot: m.Snapshot,
    runtime: str,
) -> m.IntensityRequest:
    store = _read_store_locked(review_fd, missing_ok=False)
    run = _find(store, auto_run_id)
    binding = run.get("binding")
    reviewers = binding.get("active_reviewers") if isinstance(binding, dict) else None
    if not isinstance(reviewers, list):
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    _validate_run_archives_locked(review_fd, run, reviewers=reviewers)
    if run.get("status") == "begin_reserved":
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    if run.get("status") == "stopped":
        raise m.SchemaError("AUTO_RUN_STOPPED")
    if (
        run.get("status") != "granted"
        or _active_locked(review_fd) != auto_run_id
        or not isinstance(binding, dict)
        or binding.get("runtime") != runtime
        or binding.get("snapshot") != _snapshot(snapshot)
        or binding.get("contract") != _contract()
    ):
        raise m.SchemaError("AUTO_RUN_BINDING_CHANGED")
    return _intensity_request()


def record_grant(
    cwd: Path,
    *,
    base: str,
    runtime: str,
    expected_binding_sha256: str,
    choice: str,
    reason: str,
    channel: str,
    now: Callable[[], str] = utc_now,
    token_hex: Callable[[int], str] = secrets.token_hex,
) -> dict[str, object]:
    from .policy import MAX_REASON_BYTES, _bounded_text

    if choice not in _CHOICES:
        raise m.SchemaError("AUTO_RUN_CONSENT_REQUIRED")
    if channel not in _CHANNELS:
        raise m.SchemaError("AUTO_RUN_GRANT_INVALID")
    if not isinstance(expected_binding_sha256, str) or _SHA256.fullmatch(expected_binding_sha256) is None:
        raise m.SchemaError("AUTO_RUN_GRANT_INVALID")
    reason = _bounded_text(reason, MAX_REASON_BYTES, "AUTO_RUN_GRANT_INVALID")
    root = repository_root(cwd)
    preflight_review_directory(root)
    check_ignored(root)
    with locked_review(root, create=True) as review_fd:
        _reject_successor_transition_locked(review_fd)
        binding = _binding_locked(root, review_fd, base=base, runtime=runtime, now=now)
        if binding["binding_sha256"] != expected_binding_sha256:
            raise m.SchemaError("AUTO_RUN_BINDING_CHANGED")
        store = _read_store_locked(review_fd, missing_ok=True)
        if len(store["runs"]) >= 64:
            raise m.SchemaError("AUTO_RUN_STORE_FULL")
        if any(run.get("status") not in {"stopped"} for run in store["runs"]):
            raise m.SchemaError("AUTO_RUN_ALREADY_ACTIVE")
        prior = binding["prior_terminal"]
        for previous in store["runs"]:
            previous_binding = previous.get("binding", {})
            if (
                previous_binding.get("repository_root") == binding["repository_root"]
                and all(
                    previous_binding.get("snapshot", {}).get(key) == binding["snapshot"][key]
                    for key in ("repository", "head_ref", "base_ref")
                )
                and (
                    previous_binding.get("prior_terminal") == prior
                    or prior is not None and any(
                        item.get("verdict_sha256") == prior["verdict_sha256"]
                        for item in previous.get("rounds", [])
                    )
                )
            ):
                raise m.SchemaError("AUTO_RUN_LINEAGE_RESTART_FORBIDDEN")
        try:
            identifier = token_hex(16)
        except Exception:
            raise m.SchemaError("AUTO_RUN_GRANT_INVALID") from None
        if not isinstance(identifier, str) or _RUN_ID.fullmatch(identifier) is None:
            raise m.SchemaError("AUTO_RUN_GRANT_INVALID")
        run: dict[str, object] = {
            "id": identifier,
            "schema": 1,
            "status": "granted",
            "binding": binding,
            "binding_sha256": binding["binding_sha256"],
            "max_rounds": MAX_ROUNDS,
            "rounds": [],
            "current": None,
            "cumulative_elapsed_ms": 0,
            "stop_reason": None,
            "reason": reason,
            "channel": channel,
            "created_at": now(),
            "updated_at": now(),
        }
        store["runs"].append(run)
        _write_store_locked(review_fd, store)
        _write_active_locked(review_fd, identifier)
        return dict(run)


def status(cwd: Path, *, auto_run_id: str | None = None) -> dict[str, object]:
    root = repository_root(cwd)
    preflight_review_directory(root)
    check_ignored(root)
    with locked_review(root, create=False) as review_fd:
        store = _read_store_locked(review_fd, missing_ok=False)
        run = _find(store, auto_run_id) if auto_run_id is not None else (
            store["runs"][-1] if store["runs"] else None
        )
        if run is None:
            raise m.SchemaError("AUTO_RUN_MISSING")
        return json.loads(json.dumps(run))


def stop(
    cwd: Path,
    *,
    auto_run_id: str,
    reason: str,
    now: Callable[[], str] = utc_now,
) -> dict[str, object]:
    if reason not in _CONTROLLER_STOP_REASONS:
        raise m.SchemaError("AUTO_RUN_STOP_INVALID")
    root = repository_root(cwd)
    preflight_review_directory(root)
    check_ignored(root)
    with locked_review(root, create=False) as review_fd:
        _reject_successor_transition_locked(review_fd)
        store = _read_store_locked(review_fd, missing_ok=False)
        run = _find(store, auto_run_id)
        if run.get("status") == "stopped":
            if _active_locked(review_fd) == auto_run_id:
                _remove_active_locked(review_fd, auto_run_id)
            return json.loads(json.dumps(run))
        if run.get("status") not in {"granted", "awaiting_fix", "begin_reserved"}:
            raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
        run["status"] = "stopped"
        run["stop_reason"] = reason
        run["updated_at"] = now()
        _write_store_locked(review_fd, store)
        _remove_active_locked(review_fd, auto_run_id)
        return dict(run)


def _git_bytes(root: Path, *arguments: str) -> bytes:
    try:
        result = subprocess.run(
            ["/usr/bin/git", "-C", os.fspath(root), *arguments],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
            env={
                **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
                "LC_ALL": "C",
                "LANG": "C",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_PAGER": "cat",
            },
        )
    except (OSError, subprocess.SubprocessError):
        raise m.SchemaError("AUTO_RUN_FIX_COMMITS_CHANGED") from None
    if result.returncode != 0 or len(result.stdout) > 1024 * 1024:
        raise m.SchemaError("AUTO_RUN_FIX_COMMITS_CHANGED")
    return result.stdout


def _git(root: Path, *arguments: str) -> str:
    try:
        return _git_bytes(root, *arguments).decode("ascii", "strict").strip()
    except UnicodeError:
        raise m.SchemaError("AUTO_RUN_FIX_COMMITS_CHANGED") from None


def _commit_paths(root: Path, parent: str, commit: str) -> set[str]:
    raw = _git_bytes(
        root,
        "diff-tree",
        "--no-commit-id",
        "--name-status",
        "-r",
        "-z",
        "-M",
        parent,
        commit,
    )
    fields = raw.split(b"\0")
    if fields[-1:] != [b""]:
        raise m.SchemaError("AUTO_RUN_FIX_COMMITS_CHANGED")
    fields.pop()
    paths: set[str] = set()
    index = 0
    try:
        while index < len(fields):
            status = fields[index].decode("ascii", "strict")
            index += 1
            count = 2 if status.startswith(("R", "C")) else 1
            if not re.fullmatch(r"(?:[ACDMRTUXB]|[RC][0-9]{1,3})", status):
                raise ValueError
            for _ in range(count):
                path = fields[index].decode("utf-8", "strict")
                index += 1
                if not path or "\x00" in path:
                    raise ValueError
                paths.add(path)
    except (IndexError, UnicodeError, ValueError):
        raise m.SchemaError("AUTO_RUN_FIX_COMMITS_CHANGED") from None
    return paths


def _verify_fix_commits(
    root: Path,
    *,
    prior_head: str,
    target_head: str,
    fix_commits: Sequence[str],
    allowed_paths: Sequence[str],
) -> list[str]:
    commits = list(fix_commits)
    if any(not isinstance(item, str) or _SHA1.fullmatch(item) is None for item in commits):
        raise m.SchemaError("AUTO_RUN_FIX_COMMITS_CHANGED")
    if prior_head == target_head:
        if commits:
            raise m.SchemaError("AUTO_RUN_FIX_COMMITS_CHANGED")
        return commits
    if not commits:
        raise m.SchemaError("AUTO_RUN_FIX_COMMITS_CHANGED")
    actual = _git(root, "rev-list", "--reverse", "--ancestry-path", f"{prior_head}..{target_head}").splitlines()
    if actual != commits or commits[-1] != target_head:
        raise m.SchemaError("AUTO_RUN_FIX_COMMITS_CHANGED")
    if _git(root, "rev-list", "--merges", f"{prior_head}..{target_head}"):
        raise m.SchemaError("AUTO_RUN_FIX_COMMITS_CHANGED")
    if _git(root, "rev-parse", f"{prior_head}^{{tree}}") == _git(
        root, "rev-parse", f"{target_head}^{{tree}}"
    ):
        raise m.SchemaError("AUTO_RUN_NO_PROGRESS")
    parent = prior_head
    allowed = set(allowed_paths)
    for commit in commits:
        if _git(root, "rev-parse", f"{commit}^") != parent:
            raise m.SchemaError("AUTO_RUN_FIX_COMMITS_CHANGED")
        if not _commit_paths(root, parent, commit).issubset(allowed):
            raise m.SchemaError("AUTO_RUN_FIX_SCOPE_VIOLATION")
        parent = commit
    return commits


def _execution_sha256(execution: m.Execution) -> str:
    value = execution.to_json()
    value.pop("id", None)
    return _digest(value)


def _decision_execution_sha256s(decisions: Sequence[m.Decision]) -> list[str]:
    return sorted({
        _execution_sha256(execution)
        for decision in decisions
        for execution in decision.executions
    })


def _decision_evidence(decisions: Sequence[m.Decision]) -> str | None:
    if not decisions:
        return None
    return _digest(_decision_execution_sha256s(decisions))


def _review_scope(binding: dict) -> m.BaseAdvanceReview | None:
    advance = binding.get("base_advance")
    if advance is None:
        return None
    return m.BaseAdvanceReview(
        advance["old_base_sha"], advance["new_base_sha"],
        advance["base_diff_sha256"], binding["binding_sha256"],
    )


def reserve_begin_locked(
    root: Path,
    review_fd: int,
    *,
    auto_run_id: str,
    expected_head: str,
    fix_commits: Sequence[str],
    prior: m.Verdict | None,
    prior_raw: bytes | None,
    pending: m.Verdict,
    decisions: Sequence[m.Decision],
    decisions_raw: bytes | None,
    decisions_sha256: str | None,
    now: Callable[[], str],
) -> m.BaseAdvanceReview | None:
    if not isinstance(expected_head, str) or _SHA1.fullmatch(expected_head) is None:
        raise m.SchemaError("AUTO_RUN_EXPECTED_HEAD_INVALID")
    store = _read_store_locked(review_fd, missing_ok=False)
    run = _find(store, auto_run_id)
    if run.get("status") == "stopped":
        raise m.SchemaError("AUTO_RUN_STOPPED")
    if run.get("status") not in {"granted", "awaiting_fix"}:
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    rounds = run.get("rounds")
    run_limit = run.get("max_rounds")
    if (
        type(run_limit) is not int
        or not 1 <= run_limit <= MAX_ROUNDS
        or not isinstance(rounds, list)
        or pending.round != len(rounds) + 1
        or pending.round > run_limit
    ):
        raise m.SchemaError("AUTO_RUN_ROUND_INVALID")
    binding = run.get("binding")
    if not isinstance(binding, dict):
        raise m.SchemaError("AUTO_RUN_INVALID")
    if (
        binding.get("repository_root") != os.fspath(root)
        or binding.get("runtime") != pending.producer_runtime
        or binding.get("contract") != _contract()
        or pending.policy is None
        or binding.get("policy") != pending.policy.to_json()
        or binding.get("active_reviewers") != list(pending.policy.active_reviewers)
        or binding.get("max_rounds") != run_limit
    ):
        raise m.SchemaError("AUTO_RUN_BINDING_CHANGED")
    if "base_advance" in binding:
        _verify_current_main(pending.snapshot)
        if pending.snapshot.base_sha != binding["snapshot"]["base_sha"]:
            raise m.SchemaError("AUTO_RUN_BINDING_CHANGED")
    if pending.round == 1:
        if run.get("status") != "granted" or expected_head != pending.head_sha or fix_commits:
            raise m.SchemaError("AUTO_RUN_BINDING_CHANGED")
        if binding.get("snapshot") != _snapshot(pending.snapshot):
            raise m.SchemaError("AUTO_RUN_BINDING_CHANGED")
        expected_prior = binding.get("prior_terminal")
        actual_prior = None if prior is None else {
            "verdict_sha256": hashlib.sha256(prior_raw).hexdigest(),
            "round": prior.round,
            "gate": prior.gate.status.value,
        }
        if expected_prior != actual_prior:
            raise m.SchemaError("AUTO_RUN_PRIOR_VERDICT_CHANGED")
        commits: list[str] = []
    else:
        if prior is None or prior_raw is None or prior.gate.status is not m.GateStatus.FAIL:
            raise m.SchemaError("AUTO_RUN_PRIOR_VERDICT_CHANGED")
        previous = rounds[-1]
        if (
            not isinstance(previous, dict)
            or previous.get("verdict_sha256") != hashlib.sha256(prior_raw).hexdigest()
            or previous.get("head_sha") != prior.head_sha
        ):
            raise m.SchemaError("AUTO_RUN_PRIOR_VERDICT_CHANGED")
        if expected_head != pending.head_sha:
            raise m.SchemaError("AUTO_RUN_EXPECTED_HEAD_CHANGED")
        commits = _verify_fix_commits(
            root,
            prior_head=prior.head_sha,
            target_head=expected_head,
            fix_commits=fix_commits,
            allowed_paths=binding["snapshot"]["initial_paths"],
        )
        evidence = _decision_evidence(decisions)
        if pending.head_sha == prior.head_sha:
            decision_executions = set(_decision_execution_sha256s(decisions))
            prior_executions = {
                digest
                for item in rounds
                for field in (
                    "decision_execution_sha256s",
                    "review_execution_sha256s",
                )
                for digest in item.get(field, [])
            }
            if (
                evidence is None
                or evidence in {item.get("decision_evidence_sha256") for item in rounds}
                or not decision_executions
                or decision_executions.issubset(prior_executions)
            ):
                raise m.SchemaError("AUTO_RUN_IDENTICAL_RETRY")
    evidence = _decision_evidence(decisions)
    if pending.round > 1 and decisions_raw is None:
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    decisions_archive_sha256 = (
        hashlib.sha256(decisions_raw).hexdigest() if pending.round > 1 else None
    )
    scope = _review_scope(binding)
    run["status"] = "begin_reserved"
    run["current"] = {
        "round": pending.round,
        "lifecycle_id": pending.lifecycle_id,
        "head_sha": pending.head_sha,
        "expected_head": expected_head,
        "fix_commits": commits,
        "decisions_sha256": decisions_sha256,
        "decision_evidence_sha256": evidence,
        "decision_execution_sha256s": _decision_execution_sha256s(decisions),
        "decisions_archive_sha256": decisions_archive_sha256,
        "reserved_at": now(),
    }
    run["updated_at"] = now()
    _store_bytes(store)
    if pending.round > 1:
        archive_fd = _archive_round_directory(
            review_fd, auto_run_id, pending.round - 1
        )
        try:
            _archive_create(archive_fd, "decisions.json", decisions_raw, m.MAX_REPORT_BYTES)
        finally:
            os.close(archive_fd)
    _write_store_locked(review_fd, store)
    return scope


def finalize_locked(
    review_fd: int,
    *,
    verdict: m.Verdict,
    continuation_allowed: bool = True,
    now: Callable[[], str],
) -> None:
    try:
        store = _read_store_locked(review_fd, missing_ok=True)
    except m.SchemaError:
        raise
    matches = [
        run for run in store["runs"]
        if isinstance(run.get("current"), dict)
        and run["current"].get("lifecycle_id") == verdict.lifecycle_id
    ]
    completed = [
        (run, record)
        for run in store["runs"] for record in run.get("rounds", [])
        if record.get("lifecycle_id") == verdict.lifecycle_id
    ]
    if completed:
        if matches or len(completed) != 1:
            raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
        run, record = completed[0]
        if (
            verdict.base_advance != _review_scope(run["binding"])
            or run.get("current") is not None
            or run.get("status") not in {"stopped", "awaiting_fix"}
            or record.get("verdict_sha256") != hashlib.sha256(_verdict_raw(verdict)).hexdigest()
        ):
            raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
        _validate_run_archives_locked(review_fd, run, reviewers=verdict.policy.active_reviewers)
        if run["status"] == "stopped":
            _remove_active_locked(review_fd, run["id"])
            # Reopen every archive after the marker write before publication.
            _validate_run_archives_locked(
                review_fd, run, reviewers=verdict.policy.active_reviewers
            )
        elif _active_locked(review_fd) != run["id"]:
            raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
        return
    if not matches:
        if verdict.base_advance is not None or _active_locked(review_fd) is not None:
            raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
        return
    if len(matches) != 1:
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    run = matches[0]
    if verdict.base_advance != _review_scope(run["binding"]):
        raise m.SchemaError("AUTO_RUN_BINDING_CHANGED")
    if "base_advance" in run["binding"]:
        _verify_current_main(verdict.snapshot)
    run_limit = run.get("max_rounds")
    if type(run_limit) is not int or not 1 <= run_limit <= MAX_ROUNDS:
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    stopped_during_round = run.get("status") == "stopped"
    if run.get("status") not in {"begin_reserved", "stopped"}:
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    if not stopped_during_round and _active_locked(review_fd) != run["id"]:
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    current = run["current"]
    if current.get("round") != verdict.round or verdict.gate.status is m.GateStatus.IN_PROGRESS:
        raise m.SchemaError("AUTO_RUN_STATE_INCONSISTENT")
    _validate_run_archives_locked(review_fd, run, reviewers=verdict.policy.active_reviewers)
    raw = _verdict_raw(verdict)
    report_bytes: dict[str, bytes] = {}
    inbox_fd = open_directory(
        review_fd, "inbox", create=False, code="AUTO_RUN_ARCHIVE_UNSAFE"
    )
    try:
        source_fd = open_directory(
            inbox_fd, f"round-{verdict.round}",
            create=False, code="AUTO_RUN_ARCHIVE_UNSAFE",
        )
    finally:
        os.close(inbox_fd)
    try:
        for reviewer in verdict.policy.active_reviewers:
            report_raw = read_named_file(
                source_fd, f"{reviewer}.json", maximum=m.MAX_REPORT_BYTES,
                missing="AUTO_RUN_ARCHIVE_UNSAFE", unsafe="AUTO_RUN_ARCHIVE_UNSAFE",
                exact_mode=0o600,
            )
            slot = verdict.reviewers.get(reviewer)
            if (
                slot is None
                or slot.receipt is None
                or hashlib.sha256(report_raw).hexdigest() != slot.receipt.raw_sha256
            ):
                raise m.SchemaError("REPORT_BYTES_MISMATCH")
            report_bytes[reviewer] = report_raw
    finally:
        os.close(source_fd)
    completed_at = now()
    elapsed_ms = _elapsed_ms(current.get("reserved_at"), completed_at)
    record = {
        "round": verdict.round,
        "lifecycle_id": verdict.lifecycle_id,
        "head_sha": verdict.head_sha,
        "diff_sha256": verdict.diff_sha256,
        "gate": verdict.gate.status.value,
        "blocking_count": verdict.gate.blocking_count,
        "verdict_sha256": hashlib.sha256(raw).hexdigest(),
        "verdict_archive_sha256": hashlib.sha256(raw).hexdigest(),
        "report_sha256": {
            reviewer: hashlib.sha256(report_raw).hexdigest()
            for reviewer, report_raw in report_bytes.items()
        },
        "review_execution_sha256s": sorted({
            _execution_sha256(execution)
            for reviewer in verdict.policy.active_reviewers
            for execution in verdict.reviewers[reviewer].report.executions
        }),
        "decisions_sha256": current.get("decisions_sha256"),
        "decision_evidence_sha256": current.get("decision_evidence_sha256"),
        "decision_execution_sha256s": current.get("decision_execution_sha256s"),
        "decisions_archive_sha256": current.get("decisions_archive_sha256"),
        "fix_commits": current.get("fix_commits"),
        "validation": "terminal",
        "elapsed_ms": elapsed_ms,
        "completed_at": completed_at,
    }
    run["rounds"].append(record)
    run["cumulative_elapsed_ms"] += elapsed_ms
    run["current"] = None
    if stopped_during_round:
        run["status"] = "stopped"
    elif (
        verdict.gate.status is m.GateStatus.FAIL
        and verdict.round < run_limit
        and continuation_allowed
    ):
        run["status"] = "awaiting_fix"
        run["stop_reason"] = None
    else:
        run["status"] = "stopped"
        run["stop_reason"] = (
            "INCONCLUSIVE_EVIDENCE"
            if verdict.gate.status is m.GateStatus.FAIL and not continuation_allowed
            else
            "MAX_ROUNDS"
            if verdict.gate.status is m.GateStatus.FAIL
            else verdict.gate.status.value.upper()
        )
    run["updated_at"] = now()
    # Validate the complete resulting record before creating any new archives.
    _store_bytes(store)
    archive_fd = _archive_round_directory(review_fd, run["id"], verdict.round)
    try:
        _archive_create(archive_fd, "verdict.json", raw, m.MAX_VERDICT_BYTES)
        for reviewer, report_raw in report_bytes.items():
            _archive_create(archive_fd, f"{reviewer}.json", report_raw, m.MAX_REPORT_BYTES)
    finally:
        os.close(archive_fd)
    _write_store_locked(review_fd, store)
    if run["status"] == "stopped":
        _remove_active_locked(review_fd, run["id"])
    # The caller publishes the canonical verdict only after this final read.
    _validate_run_archives_locked(review_fd, run, reviewers=verdict.policy.active_reviewers)
