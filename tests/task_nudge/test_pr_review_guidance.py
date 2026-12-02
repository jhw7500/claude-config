import pytest


START = "<!-- claude-config:pr-review:START -->"
END = "<!-- claude-config:pr-review:END -->"
HEADING = "## GitHub PR review requests — PR 리뷰 요청 (전역)\n\n"


@pytest.mark.parametrize("filename", ["AGENTS.md", "AGENTS.override.md"])
def test_installs_codex_comment_review_for_new_and_existing_prs(installer, home, run_install, filename):
    agents = home / ".codex" / filename
    agents.parent.mkdir()
    previous = installer.merge_agents_block("Operator notes\n", installer.agents_policy_block())
    previous = installer.merge_change_evidence_block(previous, installer.change_evidence_policy_block())
    previous = installer.merge_artifact_outbox_block(previous, installer.artifact_outbox_policy_block())
    agents.write_text(previous, encoding="utf-8")

    result = run_install(home)
    assert result.returncode == 0, result.stderr

    installed = agents.read_text(encoding="utf-8")
    assert installed.startswith(previous)
    assert installed.count(START) == installed.count(END) == 1
    codex = installed.split(START + "\n", 1)[1].split(END, 1)[0]
    claude = (home / ".claude/global-guidance.md").read_text(encoding="utf-8")
    claude = claude.split(HEADING, 1)[1].split("\n---", 1)[0]
    assert claude.replace("/jhw:pr", "$jhw-pr") == codex
    for rule in (
        "include the Codex GitHub App by default",
        "a newly opened PR and for follow-up reviews of commits on an existing PR",
        "Honor `--no-review` and explicit instructions to exclude Codex",
        "`--reviewers` selects which reviews to wait for",
        "current GitHub head and base OIDs for each request",
        "canonical pre-PR Tribunal creation command",
        "Use `--app-reviewers <list>` with the permitted comma-separated App IDs",
        "`--app-reviewers none` when no App is permitted",
        "Omit `--app-reviewers` for default selection",
        "the shared review label would trigger an unrequested workflow",
        "use a verified recipient-specific path or report the blocker",
        "a standalone `@codex review` PR comment",
        "reuse a request for the same head/base",
        "a new request when the head or base changes",
    ):
        assert rule in codex
    assert "jhw_pr_restrict_app_reviewers" not in codex

    result = run_install(home)
    assert result.returncode == 0, result.stderr
    assert agents.read_text(encoding="utf-8") == installed


def test_pr_review_block_rejects_overlap_with_other_guidance(installer):
    nested = f"{installer.CHANGE_EVIDENCE_START}\n{START}\n{END}\n{installer.CHANGE_EVIDENCE_END}\n"
    with pytest.raises(installer.InstallError, match="AGENTS managed blocks overlap"):
        installer.merge_guidance_blocks(nested)
