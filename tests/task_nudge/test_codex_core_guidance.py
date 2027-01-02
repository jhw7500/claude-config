from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parents[2]
GUIDANCE = REPO / "claude-md" / "global-guidance.md"
START = b"<!-- claude-config:codex-core:START -->"
END = b"<!-- claude-config:codex-core:END -->"

CODEX_CORE_HEADINGS = [
    "## Common working rules — 공통 작업 규칙 (전역)",
    "## Progress reporting — 진행상황 보고 (전역)",
    "## Prevent early exit after information gathering — 정보 수집 → 조기 종료 방지 (전역)",
    "## Validate the approach before implementing — 구현 전 접근 검증 (전역)",
    "## Re-check the primary source before judging — 판단 전 1차 출처 재확인 (전역)",
    "## Enumerate the surroundings before creating or fixing — 생성·수정 전 주변 열거 (전역)",
    "## Seek the falsifier before a causal claim — 인과 주장 전 반증 확인 (전역)",
    "## Verification command hygiene — 검증 명령 위생 (전역)",
    "## Verification: does it fail when reverted — 검증: 되돌리면 실패하는가 (전역)",
    "## Positive control before reporting a negative result — 음성 결과 보고 전 양성 대조 (전역)",
    "## HANDOFF checkpoint — HANDOFF 체크포인트 (전역)",
    "## Unattended run on request — 승인 없는 진행 (전역)",
    "## Shrink the tribunal review unit — tribunal 심사 단위 축소 (전역)",
    "## Review and verification budget — 리뷰·검증 예산 (전역)",
    "## Windows PC checks — Windows PC 확인 (전역)",
]
# Claude-only sections, and sections Codex already receives through their own managed blocks.
NOT_IN_CODEX_CORE = [
    "## File links",
    "## Change Evidence 작성 활성화 (전역)",
    "## GitHub PR review requests — PR 리뷰 요청 (전역)",
    "## Automatic notification for external async work — 외부 비동기 작업 자동 알림 (필수 규칙)",
    "## Prevent lost subagent reports — 서브에이전트 보고 유실 방지 (필수 규칙)",
    "## Reflect BG completion notifications — BG 완료 알림 자동 반영 (수동 호출 규칙)",
    "## Activate the Task Observer skill — Task Observer 스킬 활성화 (전역)",
    "## Read a skill again after a compaction — 압축 뒤 스킬 다시 읽기 (전역)",
    "## Delegate exploration — 탐색 위임 (컨텍스트 보존, 전역)",
    "## Model and effort choice — 모델·작업 강도 선택 (전역)",
    "## Offer the merge in the first question — 첫 질문에 병합까지 내놓기 (전역)",
]


def _headings(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("## ")]


def _codex_core_block(document: bytes) -> bytes:
    assert document.count(START) == document.count(END) == 1
    return document.split(START + b"\n", 1)[1].split(END, 1)[0]


def _source_span(document: bytes, index: int) -> bytes:
    start = f"<!-- claude-config:codex-core-{index}:START -->\n".encode()
    end = f"\n<!-- claude-config:codex-core-{index}:END -->".encode()
    assert document.count(start) == document.count(end) == 1
    return document.split(start, 1)[1].split(end, 1)[0]


def test_every_guidance_section_is_classified_for_codex(installer):
    """A new section must be placed inside or outside the Codex markers on purpose."""
    source = GUIDANCE.read_bytes()
    policy = installer.codex_core_policy_block(source)
    assert _headings(policy) == CODEX_CORE_HEADINGS
    outside = [h for h in _headings(source.decode()) if h not in CODEX_CORE_HEADINGS]
    assert outside == NOT_IN_CODEX_CORE


def test_codex_core_sections_install_byte_identical(home, run_install):
    codex_dir = home / ".codex"
    codex_dir.mkdir()
    agents = codex_dir / "AGENTS.md"
    old_text = b"Operator notes\n"
    agents.write_bytes(old_text)

    result = run_install(home)
    assert result.returncode == 0, result.stderr
    installed = agents.read_bytes()
    claude = (home / ".claude" / "global-guidance.md").read_bytes()
    assert installed.startswith(old_text)
    block = _codex_core_block(installed)
    for index in (1, 2, 3):
        assert _source_span(claude, index) in block
    assert block.startswith(b"Copied verbatim by the claude-config installer")
    preface = block.split(b"\n\n", 1)[0]
    assert b"Edit the source `claude-md/global-guidance.md` in the claude-config repository" in preface
    assert _headings(block.decode()) == CODEX_CORE_HEADINGS
    assert b"<!-- claude-config:codex-core-" not in installed

    result = run_install(home)
    assert result.returncode == 0, result.stderr
    assert agents.read_bytes() == installed


def _move_after(text: str, marker: str, anchor: str) -> str:
    return text.replace(marker + "\n", "", 1).replace(anchor + "\n", anchor + "\n" + marker + "\n", 1)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda t: t.replace("<!-- claude-config:codex-core-2:END -->\n", "", 1), "malformed"),
        (
            lambda t: t.replace(
                "<!-- claude-config:codex-core-1:START -->",
                "<!-- claude-config:codex-core-1:START -->\n<!-- claude-config:codex-core-1:START -->",
                1,
            ),
            "malformed",
        ),
        (
            lambda t: t.replace("<!-- claude-config:codex-core-3:START -->", "@@", 1)
            .replace("<!-- claude-config:codex-core-3:END -->", "<!-- claude-config:codex-core-3:START -->", 1)
            .replace("@@", "<!-- claude-config:codex-core-3:END -->", 1),
            "reversed",
        ),
        (
            lambda t: t.replace("<!-- claude-config:codex-core-2:START -->\n", "", 1)
            .replace("<!-- claude-config:codex-core-2:END -->\n", "", 1),
            "missing",
        ),
        (
            lambda t: _move_after(
                t, "<!-- claude-config:codex-core-1:END -->", "<!-- claude-config:file-links:END -->"
            ),
            "another managed marker",
        ),
    ],
    ids=["unpaired", "duplicate", "reversed", "missing", "nested"],
)
def test_codex_core_source_markers_fail_closed(installer, mutate, message):
    original = GUIDANCE.read_text(encoding="utf-8")
    mutated = mutate(original)
    assert mutated != original
    with pytest.raises(installer.InstallError, match=message):
        installer.codex_core_policy_block(mutated.encode())


def test_codex_core_rejects_an_empty_source_span(installer):
    source = "".join(
        f"<!-- claude-config:codex-core-{index}:START -->\n"
        + ("" if index == 1 else "## Section\n")
        + f"<!-- claude-config:codex-core-{index}:END -->\n"
        for index in (1, 2, 3)
    )
    with pytest.raises(installer.InstallError, match="codex-core-1 block in global-guidance.md is empty"):
        installer.codex_core_policy_block(source.encode())


def test_codex_core_block_rejects_overlap_with_other_managed_guidance(installer):
    original = (
        f"{installer.CODEX_CORE_START}\n{installer.FILE_LINKS_START}\n"
        f"{installer.CODEX_CORE_END}\n{installer.FILE_LINKS_END}\n"
    )
    with pytest.raises(installer.InstallError, match="AGENTS managed blocks overlap"):
        installer.merge_guidance_blocks(original)
