"""Fail-closed binding of direct PR creation to a current tribunal verdict."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import os
from pathlib import Path
import re

from .git_state import (
    GitStateError,
    _command_output,
    _physical_root,
    _validate_base,
    _validated_cwd,
    _worktree_is_dirty,
    capture_snapshot,
)
from .model import (
    MIXED_SLOT_VERDICT_SCHEMAS,
    VERDICT_SCHEMA_VERSION,
    GateStatus,
    ReviewMode,
    SchemaError,
    TribunalError,
)
from .review_context import current_contract_binding
from .shell_scan import ScanKind, is_target_environment_name, scan_pr_create
from .verdict_store import read_verdict


class GateCode(str, Enum):
    NOT_PR_CREATE = "NOT_PR_CREATE"
    PASS = "PASS"
    COMMAND_AMBIGUOUS = "COMMAND_AMBIGUOUS"
    TRIBUNAL_REQUIRED = "TRIBUNAL_REQUIRED"
    REPOSITORY_UNSUPPORTED = "REPOSITORY_UNSUPPORTED"
    VERDICT_UNSAFE = "VERDICT_UNSAFE"
    VERDICT_INVALID = "VERDICT_INVALID"
    VERDICT_STALE = "VERDICT_STALE"
    WORKTREE_DIRTY = "WORKTREE_DIRTY"
    REVIEW_INCOMPLETE = "REVIEW_INCOMPLETE"
    BLOCKERS_OPEN = "BLOCKERS_OPEN"
    ROUND_LIMIT_EXHAUSTED = "ROUND_LIMIT_EXHAUSTED"
    VERIFICATION_INCOMPLETE = "VERIFICATION_INCOMPLETE"
    USER_APPROVED = "USER_APPROVED"


@dataclass(frozen=True)
class GateDecision:
    block: bool
    code: GateCode
    reason: str | None = field(default=None, compare=False)


_UNSAFE_VERDICT_CODES = {
    "FILE_UNSAFE",
    "INBOX_DIRECTORY_UNSAFE",
    "LOCK_FILE_UNSAFE",
    "REPOSITORY_DIRECTORY_UNSAFE",
    "REVIEW_DIRECTORY_UNSAFE",
    "ROUND_DIRECTORY_UNSAFE",
    "STORE_LOCKED",
    "VERDICT_FILE_UNSAFE",
    "VERDICT_NOT_IGNORED",
}
_UNSUPPORTED_GIT_CODES = {
    "DETACHED_HEAD",
    "NOT_GIT_REPOSITORY",
    "PATH_INVALID",
    "REPLACE_REFS_UNSUPPORTED",
    "REPOSITORY_UNSUPPORTED",
}
_STALE_GIT_CODES = {"BASE_INVALID", "EMPTY_DIFF", "SNAPSHOT_CHANGED"}
_AMBIGUITY_REASON = re.compile(r"[A-Z][A-Z0-9_]{0,63}")


def _decision(
    block: bool, code: GateCode, reason: str | None = None
) -> GateDecision:
    bounded_reason = (
        reason
        if code is GateCode.COMMAND_AMBIGUOUS
        and isinstance(reason, str)
        and _AMBIGUITY_REASON.fullmatch(reason) is not None
        else None
    )
    return GateDecision(block=block, code=code, reason=bounded_reason)


def _allowed_inherited_target(name: str, value: str) -> bool:
    return (name, value) in {
        ("GIT_EDITOR", "true"),
        ("GIT_NO_REPLACE_OBJECTS", "1"),
    }


def _exact_clean_root(cwd: Path) -> tuple[Path | None, GateCode | None]:
    try:
        requested = _validated_cwd(cwd)
        root = _physical_root(requested)
        if requested.resolve(strict=True) != root:
            return None, GateCode.REPOSITORY_UNSUPPORTED
        status = _command_output(
            root, ("status", "--porcelain=v2", "-z", "--untracked-files=all")
        )
        if _worktree_is_dirty(status):
            return None, GateCode.WORKTREE_DIRTY
        return root, None
    except GitStateError as error:
        if error.code == "WORKTREE_DIRTY":
            return None, GateCode.WORKTREE_DIRTY
        return None, GateCode.REPOSITORY_UNSUPPORTED
    except Exception:
        return None, GateCode.REPOSITORY_UNSUPPORTED


def _missing_review_directory(root: Path) -> bool:
    try:
        os.lstat(root / ".review")
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _read_current_verdict(root: Path):
    if _missing_review_directory(root):
        return None, GateCode.TRIBUNAL_REQUIRED
    try:
        return read_verdict(root), None
    except SchemaError as error:
        if error.code == "VERDICT_MISSING":
            return None, GateCode.TRIBUNAL_REQUIRED
        if error.code == "VERDICT_SCHEMA_UNSUPPORTED":
            return None, GateCode.VERDICT_STALE
        if error.code in _UNSAFE_VERDICT_CODES or error.code.endswith("_UNSAFE"):
            return None, GateCode.VERDICT_UNSAFE
        return None, GateCode.VERDICT_INVALID
    except TribunalError:
        return None, GateCode.VERDICT_INVALID
    except Exception:
        return None, GateCode.VERDICT_INVALID


def _current_snapshot(root: Path, base_ref: str):
    try:
        _validate_base(root, base_ref)
    except GitStateError:
        return None, GateCode.VERDICT_INVALID
    except Exception:
        return None, GateCode.VERDICT_INVALID
    try:
        return capture_snapshot(root, base_ref), None
    except GitStateError as error:
        if error.code == "WORKTREE_DIRTY":
            return None, GateCode.WORKTREE_DIRTY
        if error.code in _UNSUPPORTED_GIT_CODES:
            return None, GateCode.REPOSITORY_UNSUPPORTED
        if error.code in _STALE_GIT_CODES:
            return None, GateCode.VERDICT_STALE
        return None, GateCode.VERDICT_INVALID
    except TribunalError:
        return None, GateCode.VERDICT_INVALID
    except Exception:
        return None, GateCode.VERDICT_INVALID


def _snapshot_is_bound(verdict, snapshot) -> bool:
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


def _consume_terminal_override(cwd: Path, verdict, runtime: str | None) -> bool:
    if runtime is None:
        return False
    from .pr_override_grant import consume_matching_grant

    return consume_matching_grant(cwd, verdict=verdict, runtime=runtime)


def _evaluate_direct_pr_create(
    cwd: Path, command: str, *, runtime: str | None = None
) -> GateDecision:
    # The bound scan requires PATH=/usr/bin:/bin on the command itself, so the
    # inherited PATH cannot influence the gh child process.
    safe_inherited_names = {"GH_CONFIG_DIR", "GH_HOST", "PATH"}
    if any(
        is_target_environment_name(name) and name not in safe_inherited_names
        and not _allowed_inherited_target(name, value)
        for name, value in os.environ.items()
    ):
        return _decision(
            True, GateCode.COMMAND_AMBIGUOUS, "TARGET_ENVIRONMENT"
        )
    if os.environ.get("GH_HOST") not in {None, "", "github.com"}:
        return _decision(
            True, GateCode.COMMAND_AMBIGUOUS, "TARGET_ENVIRONMENT"
        )

    root, preflight_error = _exact_clean_root(cwd)
    if preflight_error is not None or root is None:
        return _decision(True, preflight_error or GateCode.REPOSITORY_UNSUPPORTED)

    verdict, verdict_error = _read_current_verdict(root)
    if verdict_error is not None or verdict is None:
        return _decision(True, verdict_error or GateCode.VERDICT_INVALID)

    snapshot, snapshot_error = _current_snapshot(root, verdict.base_ref)
    if snapshot_error is not None or snapshot is None:
        return _decision(True, snapshot_error or GateCode.VERDICT_INVALID)
    if verdict.base_advance is not None:
        from .auto_run import _verify_current_main
        try:
            _verify_current_main(snapshot)
        except SchemaError:
            return _decision(True, GateCode.VERDICT_STALE)
    if not _snapshot_is_bound(verdict, snapshot):
        return _decision(True, GateCode.VERDICT_STALE)
    if (
        verdict.schema in MIXED_SLOT_VERDICT_SCHEMAS
        and verdict.contract != current_contract_binding()
    ):
        return _decision(True, GateCode.VERDICT_STALE)
    if verdict.schema in MIXED_SLOT_VERDICT_SCHEMAS:
        from .evidence_lifecycle import has_current_evidence_contract
        if not has_current_evidence_contract(verdict):
            return _decision(True, GateCode.VERDICT_STALE)
    if verdict.schema != VERDICT_SCHEMA_VERSION or verdict.policy is None:
        return _decision(True, GateCode.VERDICT_STALE)
    try:
        from .policy import resolve_policy

        current_policy = resolve_policy(
            root,
            snapshot,
            runtime=verdict.producer_runtime,
            request=verdict.policy.request,
        )
    except Exception:
        return _decision(True, GateCode.VERDICT_INVALID)
    if current_policy != verdict.policy:
        return _decision(True, GateCode.VERDICT_STALE)

    try:
        bound_scan = scan_pr_create(command, expected_base=verdict.base_ref)
    except Exception:
        return _decision(
            True, GateCode.COMMAND_AMBIGUOUS, "SCAN_FAILURE"
        )
    if bound_scan.kind is not ScanKind.PR_CREATE:
        return _decision(
            True, GateCode.COMMAND_AMBIGUOUS, bound_scan.reason
        )

    active = verdict.policy.active_reviewers
    if set(verdict.reviewers) != set("ABC"):
        return _decision(True, GateCode.VERDICT_INVALID)
    if verdict.policy.mode is ReviewMode.OFF:
        if (
            verdict.round != 1
            or verdict.gate.status is not GateStatus.SKIPPED
            or verdict.gate.blocking_count != 0
            or active
            or any(slot.status != "disabled" for slot in verdict.reviewers.values())
        ):
            return _decision(True, GateCode.VERDICT_INVALID)
        return _decision(False, GateCode.PASS)
    if any(
        verdict.reviewers[key].status != "sealed"
        or verdict.reviewers[key].report is None
        for key in active
    ) or any(
        verdict.reviewers[key].status != "disabled"
        for key in set("ABC") - set(active)
    ):
        return _decision(True, GateCode.REVIEW_INCOMPLETE)
    if verdict.round not in {1, 2, 3}:
        return _decision(True, GateCode.VERDICT_INVALID)
    if verdict.gate.status is GateStatus.IN_PROGRESS:
        return _decision(True, GateCode.REVIEW_INCOMPLETE)
    if any(
        execution.evidence_ref is not None
        for key in active
        for execution in verdict.reviewers[key].report.executions
    ):
        from .verdict_store import validate_stored_reviewer_report
        from .model import Reviewer
        try:
            report, digest = validate_stored_reviewer_report(
                root, reviewer=Reviewer.B
            )
            slot = verdict.reviewers['B']
            if (
                slot.receipt is None
                or report != slot.report
                or digest != slot.receipt.raw_sha256
            ):
                return _decision(True, GateCode.VERDICT_INVALID)
        except Exception:
            return _decision(True, GateCode.VERDICT_INVALID)
    if verdict.gate.status is GateStatus.FAIL:
        if verdict.gate.blocking_count <= 0:
            return _decision(True, GateCode.VERDICT_INVALID)
        if verdict.round == 3:
            try:
                if _consume_terminal_override(root, verdict, runtime):
                    return _decision(False, GateCode.USER_APPROVED)
            except SchemaError as error:
                if error.code.endswith("_UNSAFE"):
                    return _decision(True, GateCode.VERDICT_UNSAFE)
                return _decision(True, GateCode.VERDICT_INVALID)
            return _decision(True, GateCode.ROUND_LIMIT_EXHAUSTED)
        return _decision(True, GateCode.BLOCKERS_OPEN)
    if verdict.gate.status is GateStatus.INCONCLUSIVE:
        try:
            if _consume_terminal_override(root, verdict, runtime):
                return _decision(False, GateCode.USER_APPROVED)
        except SchemaError as error:
            if error.code.endswith("_UNSAFE"):
                return _decision(True, GateCode.VERDICT_UNSAFE)
            return _decision(True, GateCode.VERDICT_INVALID)
        return _decision(True, GateCode.VERIFICATION_INCOMPLETE)
    if verdict.gate.status is not GateStatus.PASS or verdict.gate.blocking_count != 0:
        return _decision(True, GateCode.VERDICT_INVALID)
    return _decision(False, GateCode.PASS)


_CD_PATH = r"(?:/[A-Za-z0-9._-]+)+"
_CD_PREFIX = re.compile(
    rf"cd (?:(?P<bare>{_CD_PATH})|'(?P<single>{_CD_PATH})'|\"(?P<double>{_CD_PATH})\") && "
    r"(?=PATH=/usr/bin:/bin /usr/bin/gh pr create )"
)
_BACKGROUND_TAIL = re.compile(r"&\s*(?:#[^\n]*)?\s*\Z")
_MAX_CD_PATH_BYTES = 4095


def _split_cd_prefix(command: str) -> tuple[str, str] | None:
    """Split one literal ``cd <abs> && `` prefix from the canonical command."""

    match = _CD_PREFIX.match(command)
    if match is None:
        return None
    target = match.group("bare") or match.group("single") or match.group("double")
    if len(target) > _MAX_CD_PATH_BYTES or any(
        part in {".", ".."} for part in target.split("/")[1:]
    ):
        return None
    remainder = command[match.end():]
    if "\n" in remainder or "\r" in remainder:
        return None
    if _BACKGROUND_TAIL.search(remainder) is not None:
        return None
    return target, remainder


# The gate prevents mistakes; it is not a boundary against a command that hides
# what it runs. So it judges only a command whose text shows a PR creation, and
# a scan refusal cannot stop one that shows none (issue #312).
#
# `gh` counts as a word, not inside `right` (issue #365). It is sought in the
# command as written, because in `-S"gh` or `/x\ngh` a quote or a backslash is
# what sets it apart. After `\`, `$` or `-` a word may open with an escape, a
# parameter or option letters, so there `gh` also counts at the end of the word.
_GH_NAME = re.compile(
    r"(?:(?<![a-z0-9_])|[\\$-][a-z0-9_]*?)g(?:\\\n|[\"'\\])*h(?![a-z0-9_])"
)
# `create` or `new` counts right after the word `pr`, or after an option, a
# redirection, an expansion or a brace word that comes next, because bash still
# runs `pr create` there. All but the option may touch `pr`. With another word in
# between, as in `pr-body.md new`, the text shows no PR creation (issue #391).
_PR_CREATION_NAME = re.compile(
    r"\bpr(?:\s+|(?:\s*(?:&?[<>]|[$`{])|\s+(?:-|\d+[<>])).{0,200}?\b)"
    r"(?:create|new)\b"
)


def _names_pr_creation(command: str) -> bool:
    if _GH_NAME.search(command.lower()) is not None:
        return True
    # A backslash-newline pair joins the text around it, so it goes first.
    text = re.sub(r"\\\n|[\"'\\]", "", command).replace("\n", " ").lower()
    return _PR_CREATION_NAME.search(text) is not None


def evaluate_gate(
    cwd: Path, command: str, *, runtime: str | None = None
) -> GateDecision:
    """Return a bounded decision without executing the candidate command."""

    if not _names_pr_creation(command):
        return _decision(False, GateCode.NOT_PR_CREATE)
    try:
        scan = scan_pr_create(command)
    except Exception:
        return _decision(True, GateCode.COMMAND_AMBIGUOUS, "SCAN_FAILURE")
    if scan.kind is ScanKind.NO_MATCH:
        return _decision(False, GateCode.NOT_PR_CREATE)
    if scan.kind is ScanKind.AMBIGUOUS_CANDIDATE:
        split = (
            _split_cd_prefix(command)
            if scan.reason == "UNSAFE_PR_CONTEXT"
            else None
        )
        if split is None:
            return _decision(True, GateCode.COMMAND_AMBIGUOUS, scan.reason)
        # Remaining trust: the cd form is safe only when the runtime shell's
        # ``cd`` is the builtin (for example ``type -t cd`` prints ``builtin``).
        # The hook can see only an exported ``BASH_FUNC_cd%%`` and BASH_ENV/ENV;
        # a non-exported cd function or a cd alias (Claude Code's shell snapshot
        # re-defines user functions and enables aliases; Codex uses a login
        # shell) is invisible here. Check that before using the prefix.
        if "BASH_FUNC_cd%%" in os.environ or any(
            os.environ.get(name) for name in ("BASH_ENV", "ENV")
        ):
            return _decision(True, GateCode.COMMAND_AMBIGUOUS, "TARGET_ENVIRONMENT")
        target, remainder = split
        try:
            inner = scan_pr_create(remainder)
        except Exception:
            return _decision(
                True, GateCode.COMMAND_AMBIGUOUS, "SCAN_FAILURE"
            )
        if inner.kind is not ScanKind.PR_CREATE:
            reason = (
                "SCAN_FAILURE"
                if inner.reason == "SCAN_FAILURE"
                else scan.reason
            )
            return _decision(True, GateCode.COMMAND_AMBIGUOUS, reason)
        cwd, command = Path(target), remainder
    try:
        return _evaluate_direct_pr_create(cwd, command, runtime=runtime)
    except Exception:
        return _decision(True, GateCode.VERDICT_INVALID)
