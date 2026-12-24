#!/usr/bin/python3
"""Install the shared task-nudge runtime without partial target updates."""

from __future__ import annotations

from pathlib import Path
from typing import Callable
import argparse
import os
import stat
import sys


REPO = Path(__file__).resolve().parents[1]
LIB = Path(__file__).resolve().parent / "lib"
sys.path.insert(0, str(LIB))

from runtime_hook_installer import (  # noqa: E402
    InstallError,
    PlannedWrite,
    SelectorPrecondition as _SelectorPrecondition,
    TargetSnapshot as _TargetSnapshot,
    apply_transaction as _apply_transaction,
    inspect_target as _inspect_target,
    merge_pre_tool_hook,
    read_regular_source as _read_regular_source,
    render_json_config,
    snapshot_matches as _snapshot_matches,
    strict_json_object as _parse_json_config,
    _retain_source_parent,
)


AGENTS_START = "<!-- claude-config:task-nudge:START -->"
AGENTS_END = "<!-- claude-config:task-nudge:END -->"
CHANGE_EVIDENCE_START = "<!-- claude-config:change-evidence:START -->"
CHANGE_EVIDENCE_END = "<!-- claude-config:change-evidence:END -->"
CHANGE_EVIDENCE_CONTRACT = (
    "https://github.com/jhw7500/automation/blob/"
    "0d97a63891ba4473a3a189eae643f8059b76eb56/"
    "docs/change-evidence-contract-v1.md"
)
ARTIFACT_OUTBOX_START = "<!-- claude-config:artifact-outbox:START -->"
ARTIFACT_OUTBOX_END = "<!-- claude-config:artifact-outbox:END -->"
ARTIFACT_OUTBOX_COMMAND = "/usr/bin/python3 $HOME/.claude/scripts/artifact-outbox.py"
PR_REVIEW_START = "<!-- claude-config:pr-review:START -->"
PR_REVIEW_END = "<!-- claude-config:pr-review:END -->"
FILE_LINKS_START = "<!-- claude-config:file-links:START -->"
FILE_LINKS_END = "<!-- claude-config:file-links:END -->"
CODEX_CORE_START = "<!-- claude-config:codex-core:START -->"
CODEX_CORE_END = "<!-- claude-config:codex-core:END -->"
CODEX_CORE_SOURCE_MARKERS = tuple(
    (
        f"<!-- claude-config:codex-core-{index}:START -->",
        f"<!-- claude-config:codex-core-{index}:END -->",
    )
    for index in (1, 2, 3)
)
CODEX_CORE_PREFACE = (
    "Copied verbatim by the claude-config installer from the tool-neutral sections of the "
    "Claude global guidance. Edit the source `claude-md/global-guidance.md` in the claude-config "
    "repository and reinstall; install overwrites this block and the installed copy "
    "`~/.claude/global-guidance.md`. "
    "Here a Claude skill `/jhw:<name>` means the Codex skill `$jhw-<name>`, and a Claude tool "
    "name (such as `AskUserQuestion`, `WebFetch`, `Bash` or `Edit`) means the Codex tool with "
    "the same role."
)
GLOBAL_GUIDANCE = Path("claude-md") / "global-guidance.md"
CLAUDE_MATCHER = "Edit|Write|NotebookEdit"
CLAUDE_COMMAND = "$HOME/.claude/hooks/task-nudge.sh"
CODEX_MATCHER = "apply_patch|Edit|Write"
CODEX_COMMAND = "/usr/bin/python3 $HOME/.local/share/claude-config/hooks/task-nudge-codex.py"


def load_json_config(path: Path) -> dict[str, object]:
    """Load one optional configuration object with duplicate-key rejection."""
    try:
        return _parse_json_config(path.read_bytes())
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise InstallError("cannot read JSON configuration") from error


def merge_hook_config(
    original: dict[str, object],
    *,
    matcher: str,
    command: str,
    legacy_commands: tuple[str, ...],
    home: Path,
) -> dict[str, object]:
    return merge_pre_tool_hook(
        original,
        matcher=matcher,
        command=command,
        legacy_commands=legacy_commands,
        home=home,
    )


def select_agents_path(home: Path) -> Path:
    """Select the active global Codex instruction file."""
    codex = home / ".codex"
    override = codex / "AGENTS.override.md"
    try:
        raw = override.read_bytes()
    except FileNotFoundError:
        raw = b""
    except OSError as error:
        raise InstallError("cannot read AGENTS override") from error
    try:
        nonempty = bool(raw.decode("utf-8").strip())
    except UnicodeDecodeError as error:
        raise InstallError("AGENTS override is not UTF-8") from error
    return override if nonempty else codex / "AGENTS.md"


def _managed_block_span(
    original: str, start_marker: str, end_marker: str, label: str
) -> tuple[int, int] | None:
    start_count = original.count(start_marker)
    end_count = original.count(end_marker)
    if start_count != end_count or start_count not in {0, 1}:
        raise InstallError(f"malformed AGENTS {label} markers")
    if start_count == 0:
        return None
    start = original.index(start_marker)
    end = original.index(end_marker)
    if end < start:
        raise InstallError(f"reversed AGENTS {label} markers")
    return start, end + len(end_marker)


def _merge_managed_block(
    original: str, policy: str, start_marker: str, end_marker: str, label: str
) -> str:
    """Append or replace one exact managed pair without changing outside bytes."""
    span = _managed_block_span(original, start_marker, end_marker, label)
    block = start_marker + "\n" + policy.rstrip("\n") + "\n" + end_marker
    if span is None:
        separator = "" if not original or original.endswith("\n") else "\n"
        return original + separator + block + "\n"
    start, end = span
    return original[:start] + block + original[end:]


def merge_agents_block(original: str, policy: str) -> str:
    return _merge_managed_block(original, policy, AGENTS_START, AGENTS_END, "task-nudge")


def merge_change_evidence_block(original: str, policy: str) -> str:
    return _merge_managed_block(
        original, policy, CHANGE_EVIDENCE_START, CHANGE_EVIDENCE_END,
        "change-evidence",
    )


def merge_artifact_outbox_block(original: str, policy: str) -> str:
    return _merge_managed_block(
        original, policy, ARTIFACT_OUTBOX_START, ARTIFACT_OUTBOX_END,
        "artifact-outbox",
    )


def merge_guidance_blocks(original: str, *, claude_guidance: bytes | None = None) -> str:
    """Reject overlapping managed policies before replacing any of them."""
    spans = [
        span
        for span in (
            _managed_block_span(original, AGENTS_START, AGENTS_END, "task-nudge"),
            _managed_block_span(
                original, CHANGE_EVIDENCE_START, CHANGE_EVIDENCE_END, "change-evidence"
            ),
            _managed_block_span(
                original, ARTIFACT_OUTBOX_START, ARTIFACT_OUTBOX_END, "artifact-outbox"
            ),
            _managed_block_span(original, PR_REVIEW_START, PR_REVIEW_END, "pr-review"),
            _managed_block_span(original, FILE_LINKS_START, FILE_LINKS_END, "file-links"),
            _managed_block_span(original, CODEX_CORE_START, CODEX_CORE_END, "codex-core"),
        )
        if span
    ]
    for index, first in enumerate(spans):
        for second in spans[index + 1:]:
            if max(first[0], second[0]) < min(first[1], second[1]):
                raise InstallError("AGENTS managed blocks overlap")
    updated = merge_artifact_outbox_block(
        merge_change_evidence_block(
            merge_agents_block(original, agents_policy_block()),
            change_evidence_policy_block(),
        ),
        artifact_outbox_policy_block(),
    )
    updated = _merge_managed_block(
        updated, pr_review_policy_block(), PR_REVIEW_START, PR_REVIEW_END, "pr-review"
    )
    if claude_guidance is None:
        claude_guidance = _read_regular_source(REPO / GLOBAL_GUIDANCE)
    updated = _merge_managed_block(
        updated,
        file_links_policy_block(claude_guidance),
        FILE_LINKS_START,
        FILE_LINKS_END,
        "file-links",
    )
    return _merge_managed_block(
        updated,
        codex_core_policy_block(claude_guidance),
        CODEX_CORE_START,
        CODEX_CORE_END,
        "codex-core",
    )


def codex_core_policy_block(claude_guidance: bytes) -> str:
    """Copy the marked tool-neutral guidance spans unchanged; only the preface is installer text."""
    try:
        source = claude_guidance.decode("utf-8")
    except UnicodeDecodeError as error:
        raise InstallError("global-guidance.md is not UTF-8") from error
    sections = []
    for index, (start_marker, end_marker) in enumerate(CODEX_CORE_SOURCE_MARKERS, 1):
        label = f"codex-core-{index}"
        span = _managed_block_span(source, start_marker, end_marker, f"{label} source")
        if span is None:
            raise InstallError(f"{label} block is missing from global-guidance.md")
        start, end = span
        body = source[start + len(start_marker):end - len(end_marker)].strip("\r\n")
        if not body.strip():
            raise InstallError(f"{label} block in global-guidance.md is empty")
        if "<!-- claude-config:" in body:
            raise InstallError(f"{label} block in global-guidance.md contains another managed marker")
        sections.append(body)
    return CODEX_CORE_PREFACE + "\n\n" + "\n\n---\n\n".join(sections)


def file_links_policy_block(claude_guidance: bytes) -> str:
    try:
        source = claude_guidance.decode("utf-8")
    except UnicodeDecodeError as error:
        raise InstallError("global-guidance.md is not UTF-8") from error
    span = _managed_block_span(source, FILE_LINKS_START, FILE_LINKS_END, "file-links source")
    if span is None:
        raise InstallError("file-links block is missing from global-guidance.md")
    start, end = span
    body_start = start + len(FILE_LINKS_START)
    body_end = end - len(FILE_LINKS_END)
    policy = source[body_start:body_end].strip("\r\n")
    if not policy.strip():
        raise InstallError("file-links block in global-guidance.md is empty")
    return policy


def agents_policy_block() -> str:
    """Return the fallback policy kept semantically aligned with Task 3."""
    return (
        "첫 실질 변경 전에, 현재 세션에서 native [TASK-NUDGE]를 이미 받았거나 Task 선택을 이미 결정했다면 반복하지 않는다. "
        "그렇지 않으면 다음 stateless checker를 한 번 실행한다(설치/credential/Project Control mutation은 하지 않는다):\n"
        '/usr/bin/python3 $HOME/.local/share/claude-config/hooks/task-nudge-codex.py --manual-check --cwd "$PWD"\n'
        "반환된 repository_slug와 registration_status에 다음 우선순서를 적용해 하나만 추천한다: "
        "(1) 이미 결정됨·제외 작업(조회/Q&A·단순 문서/설정·subagent)은 Task 없이 진행; "
        "(2) backlog(unknown 포함)는 등록 상태와 무관하게 GitHub Issue만 제안하고 Task/Claim을 시작하지 않음; "
        "(3) 즉시 작업의 unknown이면 등록 여부를 가정하지 말고 현재 변경을 중단하고 bounded 오류의 복구 필요만 알림; "
        "(4) 등록 저장소의 즉시 작업은 기존 Issue 또는 반복 증거면 Formal Issue Task, 현재 세션의 제한 작업이면 Temporary Task, "
        "조정 비용보다 작으면 Task 없음; "
        "(5) 미등록 저장소의 즉시 작업은 반복 증거가 있을 때만 Project/Repository 등록만 먼저 제안하고, 아니면 Task 없음.\n"
        "반복·다중 세션 증거는 다음 셋뿐이다: 사용자의 장기·반복·여러 세션 명시, "
        "기존 GitHub Issue·승인된 계획·Handoff, 여러 구현 단계와 검증이 필요한 아키텍처 작업. "
        "파일 수나 저장소 안에 있다는 사실은 증거가 아니다.\n"
        "GitHub Issue 생성, Project/Repository 등록, Formal 또는 Temporary Task 시작은 각각 별도의 명시적 사용자 승인 후에만 한다. "
        "앞 단계 승인은 다음 단계를 승인하지 않는다. 사용자가 승인 없이 진행하라고 명시한 작업은 ~/.claude/guidance/unattended-run.md를 따른다.\n"
    )


def change_evidence_policy_block() -> str:
    """Mirror the Claude guidance section; only host and skill names differ."""
    return (
        "커밋 생성 또는 PR 본문 생성·갱신을 실제로 준비할 때만 적용한다. "
        "조회·설명·코드 편집만 하는 작업에는 적용하지 않는다.\n"
        "\n"
        f"- [Change Evidence Contract v1 정본]({CHANGE_EVIDENCE_CONTRACT})을 참조하고, "
        "Codex에서는 `$jhw-commit`(직접/PR용 커밋) 또는 `$jhw-pr`(PR 본문 작성·검증)를 참조한다. "
        "이미 해당 작성 스킬을 적용했다면 중복 호출하지 않는다.\n"
        "- 커밋 메시지 또는 PR 본문에 변경 이유·실제 검증·확인된 참조가 빠졌다면 실행 전에 "
        "누락을 알리고 정본 스킬로 보완한다. 검증하지 않은 결과나 Issue/PR 관계를 만들지 않는다. "
        "스킬이 설치되지 않았다면 배포 누락을 알리고 계약을 충족한 척하지 않는다.\n"
        "- origin이 `github.com/jhw7500/*`인 저장소의 커밋은 제목의 결과문과 필드 내용을 한국어로 쓰고, "
        "`type(scope)`·필드 제목·트레일러·명령·경로·식별자·오류 코드와 도구가 읽는 고정 문구"
        "(`Not run:`, `Closes #N` 같은 닫기 키워드, `review-fix round N`)는 원문 그대로 둔다. "
        "작성 스킬을 거치지 않은 커밋에도 적용하며, 그 밖의 저장소는 그 저장소의 언어 관례를 따른다.\n"
        "- 이 지침은 안내 전용이며 Issue·PR·commit을 자동 생성하지 않는다. "
        "Task 선택은 task-nudge, PR 생성 허가는 pre-PR Tribunal가 담당한다. "
        "PR은 pre-PR Tribunal의 canonical command로만 생성하고, "
        "`$jhw-pr`의 생성 명령(`--repo`·변수 인자 포함)은 실행하지 않는다. "
        "PR 본문은 `$jhw-pr`의 작성·검증 단계를 통과한 파일을 그대로 넘긴다. "
        "jhw7500 저장소의 커밋 형식 위반은 커밋 시점 게이트가 막고, 사용자가 승인하면 그 커밋 1건만 통과한다. "
        "그 밖의 git 명령을 차단하거나 Tribunal 재심사를 호출하지 않는다.\n"
    )


def artifact_outbox_policy_block() -> str:
    """Point Codex at the outbox; only an interactive Claude Code session can publish."""
    return (
        "사용자가 확정한 문서를 claude.ai 계정의 Artifact로 저장해 달라고 할 때만 적용한다. "
        "Codex는 Artifact를 직접 발행할 수 없다. `/login`한 대화형 Claude Code 세션만 발행할 수 있다.\n"
        "\n"
        f"- 문서를 `{ARTIFACT_OUTBOX_COMMAND} export --title '<제목>' --source <파일>`로 내보낸다. "
        "기존 Artifact를 갱신하는 요청이면 `--update-url <claude.ai artifact URL>`을 더한다.\n"
        "- 출력의 `entry`와 `next_step`을 사용자에게 그대로 전한다. 발행과 확인은 그 안내대로 "
        "Claude Code의 `artifact-publish` skill이 한다. Codex 쪽에서 저장이나 발행이 끝났다고 말하지 않는다.\n"
        "- 스크립트가 없거나 거부하면 그 메시지를 전하고, 다른 경로로 발행을 시도하지 않는다.\n"
    )


def pr_review_policy_block() -> str:
    """Mirror the Claude PR review request guidance with the Codex skill name."""
    return (
        "When the user asks to request a GitHub PR review, include the Codex GitHub App by default "
        "for a newly opened PR and for follow-up reviews of commits on an existing PR. "
        "Honor `--no-review` and explicit instructions to exclude Codex or use only named reviewers. "
        "In `$jhw-pr`, `--reviewers` selects which reviews to wait for.\n"
        "\n"
        "- Confirm the target repository, PR number, and current GitHub head and base OIDs for each request. "
        "For a new PR, use the PR returned by the canonical pre-PR Tribunal creation command.\n"
        "- Resolve recipient restrictions before requesting reviews. Use `--app-reviewers <list>` "
        "with the permitted comma-separated App IDs or `--app-reviewers none` when no App is permitted. "
        "Omit `--app-reviewers` for default selection. For a named-only request, use the named "
        "providers' individual request paths if the shared review label would trigger an unrequested workflow. "
        "If the installed skill lacks `--app-reviewers`, use a verified recipient-specific path or report the blocker.\n"
        "- Use the installed `$jhw-pr` App request flow for a standalone `@codex review` PR comment. "
        "Apply its repository eligibility check and App review budget. "
        "If the active review flow already requested Codex, reuse its request. "
        "Let the App request flow reuse a request for the same head/base and send a new request "
        "when the head or base changes. Report the request comment link or the reason the request could not be sent.\n"
    )


def _validate_home(home: Path) -> None:
    """Require an existing real HOME after a descriptor-anchored path walk."""
    if not home.is_absolute():
        raise InstallError("HOME is unavailable")
    _inspect_target(PlannedWrite(home / ".task-nudge-home-probe", b"", 0o600, False))
    try:
        metadata = home.lstat()
    except OSError as error:
        raise InstallError("HOME is unavailable") from error
    if not stat.S_ISDIR(metadata.st_mode):
        raise InstallError("HOME is unavailable")


def build_plan(
    repo: Path,
    home: Path,
    *,
    before_source_open: Callable[[Path], None] | None = None,
) -> list[PlannedWrite]:
    """Validate every input and return the complete task-nudge write set."""
    repo = Path(repo)
    home = Path(home)
    _validate_home(home)

    source_names = (
        "task_nudge.py",
        "task-nudge-claude.py",
        "task-nudge-codex.py",
        "task-nudge.sh",
    )
    with _retain_source_parent(repo / "hooks"):
        sources = {
            name: _read_regular_source(
                repo / "hooks" / name,
                before_open=before_source_open,
            )
            for name in source_names
        }

    claude_config = home / ".claude" / "settings.json"
    codex_config = home / ".codex" / "hooks.json"
    claude_snapshot = _inspect_target(PlannedWrite(claude_config, b"", 0o600, True))
    codex_snapshot = _inspect_target(PlannedWrite(codex_config, b"", 0o600, True))
    claude_raw = claude_snapshot.data if claude_snapshot.exists else None
    codex_raw = codex_snapshot.data if codex_snapshot.exists else None
    claude_value = merge_hook_config(
        {} if claude_raw is None else _parse_json_config(claude_raw),
        matcher=CLAUDE_MATCHER,
        command=CLAUDE_COMMAND,
        legacy_commands=(CLAUDE_COMMAND,),
        home=home,
    )
    codex_value = merge_hook_config(
        {} if codex_raw is None else _parse_json_config(codex_raw),
        matcher=CODEX_MATCHER,
        command=CODEX_COMMAND,
        legacy_commands=(),
        home=home,
    )

    override = home / ".codex" / "AGENTS.override.md"
    override_snapshot = _inspect_target(PlannedWrite(override, b"", 0o600, True))
    override_raw = override_snapshot.data if override_snapshot.exists else None
    try:
        override_nonempty = override_raw is not None and bool(
            override_raw.decode("utf-8").strip()
        )
    except UnicodeDecodeError as error:
        raise InstallError("AGENTS override is not UTF-8") from error
    agents_path = override if override_nonempty else home / ".codex" / "AGENTS.md"
    agents_snapshot = (
        override_snapshot
        if override_nonempty
        else _inspect_target(PlannedWrite(agents_path, b"", 0o600, True))
    )
    agents_raw = agents_snapshot.data if agents_snapshot.exists else None
    try:
        agents_original = "" if agents_raw is None else agents_raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise InstallError("active AGENTS file is not UTF-8") from error
    claude_guidance = _read_regular_source(repo / GLOBAL_GUIDANCE)
    agents_data = merge_guidance_blocks(agents_original, claude_guidance=claude_guidance).encode("utf-8")

    installed = home / ".local" / "share" / "claude-config" / "hooks"
    plans = [
        PlannedWrite(installed / "task_nudge.py", sources["task_nudge.py"], 0o600, True),
        PlannedWrite(
            installed / "task-nudge-claude.py",
            sources["task-nudge-claude.py"],
            0o600,
            True,
        ),
        PlannedWrite(
            installed / "task-nudge-codex.py",
            sources["task-nudge-codex.py"],
            0o600,
            True,
        ),
        PlannedWrite(
            home / ".claude" / "hooks" / "task-nudge.sh",
            sources["task-nudge.sh"],
            0o700,
            True,
            allow_legacy_symlink=True,
        ),
        PlannedWrite(claude_config, render_json_config(claude_value), 0o600, True),
        PlannedWrite(codex_config, render_json_config(codex_value), 0o600, True),
        PlannedWrite(home / ".claude" / "global-guidance.md", claude_guidance, 0o644, True),
        PlannedWrite(agents_path, agents_data, 0o600, True),
    ]
    build_snapshots = {
        claude_config: claude_snapshot,
        codex_config: codex_snapshot,
        agents_path: agents_snapshot,
    }
    seen: set[Path] = set()
    validated_plans: list[PlannedWrite] = []
    for plan in plans:
        if plan.path in seen:
            raise InstallError("duplicate planned target")
        seen.add(plan.path)
        snapshot = build_snapshots.get(plan.path)
        current = _inspect_target(plan)
        if snapshot is not None and not _snapshot_matches(current, snapshot):
            raise InstallError("planned target changed while building plan")
        if snapshot is None:
            snapshot = current
        validated_plans.append(
            PlannedWrite(
                plan.path,
                plan.data,
                plan.mode,
                plan.backup,
                allow_legacy_symlink=plan.allow_legacy_symlink,
                precondition=snapshot,
                selector_preconditions=(
                    (_SelectorPrecondition(override, override_snapshot),)
                    if plan.path == agents_path
                    else ()
                ),
            )
        )
    return validated_plans


def apply_transaction(writes, **kwargs):
    return _apply_transaction(writes, namespace="task-nudge", **kwargs)


def _cli_home(value: str | None) -> Path:
    raw = value if value is not None else os.environ.get("HOME")
    if not isinstance(raw, str) or not raw or not Path(raw).is_absolute():
        raise InstallError("HOME must be an absolute path")
    return Path(raw)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install transactional task-nudge runtime")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--home")
    arguments = parser.parse_args(argv)
    repo = Path(arguments.repo)
    if not repo.is_absolute():
        print("install-task-nudge: --repo must be absolute", file=sys.stderr)
        return 2
    try:
        plans = build_plan(repo, _cli_home(arguments.home))
        changed = apply_transaction(plans)
    except InstallError as error:
        print(f"install-task-nudge: {error}", file=sys.stderr)
        return 1
    print(
        f"task-nudge installed ({len(changed)} changed); "
        "review and trust the Codex hook with /hooks"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
