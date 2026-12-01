import subprocess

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
        "for both wait selection and `jhw_pr_request_eligible_apps`",
        "When `codex` is in the filtered App list",
        "a standalone `@codex review` PR comment",
        "reuse a request for the same head/base",
        "a new request when the head or base changes",
    ):
        assert rule in codex

    result = run_install(home)
    assert result.returncode == 0, result.stderr
    assert agents.read_text(encoding="utf-8") == installed


def test_pr_review_block_rejects_overlap_with_other_guidance(installer):
    nested = f"{installer.CHANGE_EVIDENCE_START}\n{START}\n{END}\n{installer.CHANGE_EVIDENCE_END}\n"
    with pytest.raises(installer.InstallError, match="AGENTS managed blocks overlap"):
        installer.merge_guidance_blocks(nested)


@pytest.mark.parametrize(
    ("mode", "eligible", "allowed", "expected_apps"),
    [
        ("request", "codex\ngemini-code-assist", None, ["codex", "gemini-code-assist"]),
        ("request", "codex\ngemini-code-assist", "claude", []),
        ("request", "codex\ngemini-code-assist", "gemini-code-assist", ["gemini-code-assist"]),
        ("request", "codex\ngemini-code-assist", "codex,claude", ["codex"]),
        ("request", "codex", "", []),
        ("request", "gemini-code-assist", "codex", []),
        ("auto=true", "codex", None, ["codex"]),
        ("skip", "codex", "codex", []),
        ("auto=false", "codex", None, []),
    ],
    ids=[
        "default", "claude-only", "exclude-codex", "include-codex", "no-apps",
        "codex-unavailable", "auto-on", "no-review", "auto-off",
    ],
)
def test_installed_guidance_filters_app_dispatch_before_budget_and_comment(
    installer, mode, eligible, allowed, expected_apps,
):
    _, fence, body = installer.pr_review_policy_block().partition("```bash\n")
    assert fence, "Expected an App selection step in the installed guidance"
    selection = body.split("\n```", 1)[0]
    fake_round = r"""
set -eu
mode="$1"
JHW_PR_ELIGIBLE_APPS="$2"
JHW_PR_AVAILABLE_WORKFLOWS='claude-code-review.yml'
JHW_PR_REVIEWERS_FILTER='claude'
shift 2

jhw_pr_select_expected_reviewers() {
  [[ -z "$JHW_PR_AVAILABLE_WORKFLOWS" ]] || return 4
  local reviewer
  local -a names
  IFS=, read -r -a names <<< "$1"
  for reviewer in "${names[@]}"; do
    if grep -Fqx -- "$reviewer" <<< "$JHW_PR_ELIGIBLE_APPS"; then
      printf '%s\n' "$reviewer"
    fi
  done
}

jhw_pr_request_eligible_apps() {
  local app
  while IFS= read -r app; do
    if [[ -n "$app" ]]; then
      printf 'budget %s\ncomment %s\n' "$app" "$app"
    fi
  done <<< "$2"
}

case "$mode" in
  request|auto=true)
    jhw_pr_restrict_app_reviewers "$@" || exit "$?"
    [[ "$JHW_PR_AVAILABLE_WORKFLOWS" == claude-code-review.yml ]]
    jhw_pr_request_eligible_apps round-head "$JHW_PR_ELIGIBLE_APPS"
    ;;
esac
"""
    args = [] if allowed is None else [allowed]
    result = subprocess.run(
        ["/bin/bash", "-c", selection + "\n" + fake_round, "review", mode, eligible, *args],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"{effect} {app}" for app in expected_apps for effect in ("budget", "comment")
    ]
