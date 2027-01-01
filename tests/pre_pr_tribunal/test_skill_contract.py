import json
import os
from pathlib import Path
import re
import shlex
import subprocess

import pytest

from pre_pr_tribunal import cli
from pre_pr_tribunal.telemetry import read_ledger
from pre_pr_tribunal.model import (
    REPORT_TEXT_CONTRACT_VERSION,
    Reviewer,
    Snapshot,
    parse_decisions,
    parse_reviewer_report,
)


ROOT = Path(__file__).resolve().parents[2] / "skills" / "pre-pr-tribunal"
REPOSITORY_ROOT = ROOT.parents[1]
REFERENCES = (
    "references/reviewer-a.md",
    "references/reviewer-b.md",
    "references/reviewer-c.md",
    "references/report-schema.md",
)
PR_GATE = "references/pr-gate.md"
ROUND = "references/round.md"
# The controller's procedure, in reading order: the page that every session holds, then the files of a round.
CONTROLLER = ("SKILL.md", ROUND, "references/recovery.md", "references/evidence-reuse.md")
REPORT_KEYS = {
    "schema",
    "reviewer",
    "round",
    "snapshot",
    "status",
    "findings",
    "executions",
    "claims",
    "prior_decisions",
}
CLI = '/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py"'
SNAPSHOT = Snapshot(
    schema=1,
    repository="owner/repository",
    base_ref="main",
    base_sha="0" * 40,
    head_ref="refs/heads/feature",
    head_sha="1" * 40,
    merge_base_sha="0" * 40,
    diff_sha256="a" * 64,
    paths=(),
    initial_paths=("src/example.py",),
    created_at="2026-09-01T00:00:00Z",
)


def text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def controller() -> str:
    return "\n".join(text(name) for name in CONTROLLER)


def json_example(markdown: str, label: str):
    pattern = rf"<!-- {re.escape(label)} -->\s*```json\s*(.*?)\s*```"
    match = re.search(pattern, markdown, re.DOTALL)
    assert match is not None, f"missing JSON example: {label}"
    return json.loads(match.group(1))


def numbered_steps(skill: str) -> dict[int, str]:
    matches = list(re.finditer(r"(?m)^(\d+)\. (.*?)(?=^\d+\. |\Z)", skill, re.DOTALL))
    return {int(match.group(1)): match.group(2) for match in matches}


def test_one_shared_skill_has_valid_front_matter_and_explicit_references():
    skill = text("SKILL.md")
    front_matter = re.match(r"\A---\n(.*?)\n---\n", skill, re.DOTALL)
    assert front_matter is not None
    assert re.search(r"(?m)^name:\s*pre-pr-tribunal\s*$", front_matter.group(1))
    assert not (ROOT.parent / "pre-pr-tribunal-claude").exists()
    assert not (ROOT.parent / "pre-pr-tribunal-codex").exists()
    for reference in REFERENCES:
        assert reference in controller()


def test_skill_encodes_the_exact_ordered_ten_step_state_machine():
    skill = controller()
    steps = numbered_steps(skill)
    assert list(steps) == list(range(1, 11))
    assert all(reference in steps[1] for reference in REFERENCES)
    assert "clean worktree" in steps[2] and "no other writer" in steps[2]
    assert "codex features list" in steps[2]
    assert "hooks" in steps[2] and "multi_agent" in steps[2]
    assert "Agent" in steps[2]
    assert "begin --base" in steps[3] and "--decisions" in steps[3]
    assert CLI in steps[3]
    assert "installed CLI" in steps[4]
    assert "context --reviewer X" in steps[4]
    assert "active_reviewers" in steps[4]
    assert "active" in steps[5] and "parallel" in steps[5]
    assert "peer" in steps[5]
    assert "Every active role" in steps[6] and "terminal" in steps[6]
    assert "malformed" in steps[6] and "non-pass" in steps[6]
    assert 'cli.py" finalize' in steps[7]
    assert "finalize --reviewer-a" not in steps[7]
    assert CLI in steps[7]
    assert "active sealed receipts" in steps[7]
    assert "never execute" in steps[8] and "verbatim" in steps[8]
    assert "initial_paths" in steps[9] and "review-fix round N" in steps[9]
    assert "one decision" in steps[10] and "round 4" in steps[10]
    assert "gh pr create" in steps[10]


def test_one_request_stops_after_one_round_and_requires_a_new_request_for_followup():
    skill = controller()
    page = text("SKILL.md")  # These hold when no file of the procedure is open.
    steps = numbered_steps(skill)
    assert "One user request authorizes at most one decision round" in page
    assert 'A natural-language request such as "심사해줘"' in page
    assert "An explicit `$pre-pr-tribunal` invocation" in page
    assert "active reviewer count and names" in steps[3]
    assert "estimated elapsed-time/cost range" in steps[3]
    assert "one-round invocation maximum" in steps[3]
    assert "stop condition" in steps[3]
    assert "report the blocker IDs" in steps[8]
    assert "stop immediately: do not fix, commit, run tests for a fix, or call another `begin`" in steps[8]
    assert "do not obtain evidence or restart automatically" in steps[8]
    assert "Only after a new explicit user request" in steps[9]
    assert "A request to fix does not itself authorize re-review" in steps[9]
    assert "Run targeted regression tests" in steps[9]
    assert "full test suite at most once" in steps[9]
    assert "Only after a new explicit user request to re-review" in steps[10]
    assert "at most one complete A/B/C round" in steps[10]
    assert "A general \"keep going\" instruction from before the FAIL" in steps[10]
    assert "at least every 60 seconds" in page
    assert "A user stop/cancel request halts new dispatch" in page
    assert 're-review-preview --base "$BASE" --runtime "$RUNTIME" --round "$ROUND"' in skill
    assert "--verdict-sha256 \"<shown verdict_sha256>\"" in skill
    assert "--binding-sha256 \"<shown binding_sha256>\"" in skill
    assert "consumed once under the review lock" in skill
    assert "an intensity grant or earlier general instruction" in skill.lower()


def test_intensity_is_announced_and_changed_only_on_the_users_request():
    step = numbered_steps(controller())[3]
    assert "the changed paths decide the intensity" in step
    assert "do not ask the user to choose it" in step
    assert "without waiting for an answer about the intensity" in step
    assert "only when the user asks for another intensity in their own words" in step
    assert "Only when the user explicitly approves the lower value" in step
    assert "Never choose or suggest a value yourself" in step
    assert "Unless the user approved a lowering for this round" in step
    assert "always run `intensity-grant --base \"$BASE\" --runtime \"$RUNTIME\" --revoke` right before that `begin`" in step
    assert "When it prints `\"revoked\":true`, tell the user" in step
    restart = controller()
    restart = restart[restart.index("When one is there before a new round 1"):]
    assert restart.index("`intensity-grant` revocation") < restart.index("run `re-review-preview`")
    guidance = (REPOSITORY_ROOT / "claude-md/guidance/tribunal-review-units.md").read_text()
    assert "고르라고 묻지 않고" in guidance
    for document in (controller(), text("references/auto-run.md"), guidance):
        assert "100 유지" not in document
        assert "intensity question" not in document
        assert "강도 질문" not in document


def test_user_decides_whether_reviewer_b_may_run_an_external_read_only_test():
    step = numbered_steps(controller())[3]
    rule = step[step.index("When only your own limit on the reviewers"):step.index("Also check every quantitative")]
    assert "a committed test that reads an external device or service without changing anything there" in rule
    assert "ask the user in the same message whether B may run exactly that test, and how many times in all" in rule
    assert "wait for the answer before `begin`, in an unattended run too" in rule
    assert "Do not ask for a test that changes something there: B's role forbids it" in rule
    # The rule must not open what the role itself forbids.
    assert "Run only bounded, safe, read-only commands selected by you" in text("references/reviewer-b.md")


def test_automatic_run_starts_only_from_the_users_own_words():
    skill = text("SKILL.md")
    assert "Do not ask which way to run: the default is one round." in skill
    assert "starts only when the user asks for it in their own words" in skill
    assert "before you record the grant, show active reviewers" in skill
    assert "Before you record the grant, show the installed" in text("references/auto-run.md")


def test_reviewer_b_only_round_requires_both_pr_reviews():
    from pre_pr_tribunal import policy

    marker = "single-mode-reviewer-b-only"
    assert marker in Path(policy.__file__).read_text(encoding="utf-8")
    step = numbered_steps(controller())[8]
    assert f"When the bound policy's reasons contain `{marker}`" in step
    assert "Request both the Claude and the Codex review on that PR" in step
    assert "tell the user which one before the merge" in step
    unattended = (REPOSITORY_ROOT / "claude-md/guidance/unattended-run.md").read_text()
    assert "after a round that only Reviewer B ran both the Claude" in unattended
    items = numbered_steps(unattended)
    assert "after a round that only Reviewer B ran, both reviews are among them" in " ".join(
        items[7].split()
    )
    assert "or the Claude or the Codex review that item 7 needs cannot be requested" in " ".join(
        items[8].split()
    )


def test_reviewer_b_judges_prose_itself_when_reviewer_a_does_not_run():
    role = text("references/reviewer-b.md")
    assert "belongs to Reviewer A" in role
    step = numbered_steps(controller())[5]
    rule = step[step.index("contain `single-mode-reviewer-b-only`, tell Reviewer B"):]
    assert "in its dispatch prompt that Reviewer A does not run in this round" in rule
    assert "B itself judges every prose question that its role reference leaves to Reviewer A" in rule
    assert "never passes one over as Reviewer A's" in rule
    assert "budget did not reach goes into its report as an `unverified` claim" in rule
    assert "`BUDGET_EXHAUSTED:` reason" in rule


def test_pass_places_pr_appendix_inside_impact_and_risks_field():
    step = numbered_steps(controller())[8]
    assert "append non-empty `pr_appendix` to the PR body" not in step
    assert step.index(
        "If `finalize` passes, report the bound HEAD and diff SHA-256"
    ) < step.index("If `pr_appendix` is non-empty")
    assert "`### Impact and risks` field, put the appendix inside that field" in step
    assert "replace the whole field value" in step
    assert "only an `Unknown:` or `Not applicable:` sentinel" in step
    assert "never as a new heading or after the last field" in step
    assert "validate the edited body again before PR creation" in step
    assert "if that fails, do not create a PR" in step


def test_pass_recommends_pushing_and_bounds_re_review_of_advisory_fixes():
    step = numbered_steps(controller())[8]
    assert "recommend pushing with any `pr_appendix` findings left as advisories in the PR body" in step
    assert "only as one fix of every collected advisory and PR review finding" in step
    assert "how many PASS lifecycles this branch has already run and their review time" in step
    assert "Once the branch has passed twice, never mark a re-review of such a fix as the recommended option" in step
    assert "If you cannot establish that count, show it as unknown and treat the branch as having passed twice" in step
    assert "If no PR exists yet, a fix commit makes this PASS stale" in step
    assert "prefer creating the PR at the PASS HEAD first, then pushing the fix to the open PR" in step
    assert step.index("validate the edited body again before PR creation") < step.index(
        "recommend pushing with any `pr_appendix` findings"
    ) < step.index("If it is FAIL")


def test_global_guidance_bounds_the_post_pass_re_review_the_same_way():
    guidance = (REPOSITORY_ROOT / "claude-md" / "guidance" / "tribunal-review-units.md").read_text(encoding="utf-8")
    rule = guidance[guidance.index("6. **PASS 뒤의 비차단 지적은 모아서 한 번에 고친다.**"):]
    rule = rule[:rule.index("\n7. ")]
    assert "한 번에 고친 뒤 lifecycle 한 번으로\n   재심사한다" not in rule
    assert "같은 branch가 이미 두 번 PASS했거나 그 횟수를 확인할 수 없으면" in rule
    assert "권장 선택지로 두지 않고 누적 PASS 횟수와 리뷰 시간을 보이며 사용자에게 묻는다" in rule
    assert "PR이 아직 없으면 고친 커밋이 PASS를 stale로 만들어 PR 생성에 새 PASS가 필요하다" in rule
    assert "PASS HEAD에서 PR을 먼저 만들고, 수정은 열린 PR에 push한다" in rule


def test_skill_limits_terminal_user_override_to_exact_one_shot_contract():
    skill = controller()
    assert "ROUND_LIMIT_EXHAUSTED" in skill
    assert "VERIFICATION_INCOMPLETE" in skill
    assert 'pr-override-preview --runtime "$RUNTIME"' in skill
    assert 'pr-override-grant --runtime "$RUNTIME"' in skill
    assert '--verdict-sha256 "<shown verdict_sha256>"' in skill
    assert '--reason "<the user\'s answer>" --relayed' in skill
    assert 'pr-override-grant --runtime "$RUNTIME" --revoke' in skill
    assert "`PATH=/usr/bin:/bin`" in skill
    assert "executable `/usr/bin/gh`" in skill
    assert "`pr create --base <verdict-base>`" in skill
    assert "one exact canonical command" in skill
    assert "failed command requires a new explicit user approval" in skill
    assert "earlier-round FAIL" in skill
    assert "stale or dirty snapshot" in skill


def test_runtime_dispatch_is_native_parallel_and_does_not_invent_omx_authority():
    skill = controller()
    assert "Claude" in skill and "Agent" in skill
    assert "Codex" in skill and "collaboration.spawn_agent" in skill
    assert "foreground" in skill
    selector = '`agent_type="tribunal-reviewer-b"`'
    assert selector in numbered_steps(skill)[5]
    assert "agent_type" not in skill.replace(selector, "")
    assert "OMX" not in skill


def test_later_round_context_is_originating_reviewer_only():
    skill = controller()
    isolation = re.search(
        r"<!-- isolation-contract -->(.*?)<!-- isolation-contract-end -->",
        skill,
        re.DOTALL,
    )
    assert isolation is not None
    body = isolation.group(1)
    for reviewer in "ABC":
        assert (
            f"Reviewer {reviewer} receives only Reviewer {reviewer}'s prior findings "
            f"and decisions"
        ) in body
    assert "Do not send any peer report" in body
    assert "controlling session" in body and "writes" in body


def test_skill_requires_detached_per_reviewer_views_and_bounded_failure_cleanup():
    skill = controller()
    steps = numbered_steps(skill)
    view_contract = re.search(
        r"<!-- reviewer-view-contract -->(.*?)<!-- reviewer-view-contract-end -->",
        skill,
        re.DOTALL,
    )
    assert view_contract is not None
    body = view_contract.group(1)
    assert "git worktree add --detach" in steps[5]
    assert "BOUND_HEAD" in steps[5]
    assert "VIEW_X" in steps[5] and "active reviewer" in steps[5]
    assert "dedicated cwd" in steps[5]
    assert "not an OS security sandbox" in body
    assert "does not expose a cwd argument" in body
    assert "do not fabricate a cwd field" in body
    assert "every tool call's workdir" in body
    assert "test ! -e \"$VIEW/.review\"" in body
    assert "git worktree remove \"$VIEW\"" in steps[6]
    assert "git worktree remove --force" not in steps[6]
    for token in ("failed", "timed-out", "malformed", "user intervention"):
        assert token in steps[6]
    assert "do not fabricate" in steps[6]
    assert "do not reset" in steps[6]
    assert "do not delete" in steps[6]


def test_partial_view_or_dispatch_failure_tracks_and_cleans_only_acquired_resources():
    steps = numbered_steps(controller())
    creation = steps[5]
    cleanup = steps[6]
    assert "CREATED_VIEWS" in creation
    assert "STARTED_REVIEWERS" in creation
    assert creation.index("CREATED_VIEWS") < creation.index("git worktree add --detach")
    assert creation.index("git worktree add --detach") < creation.index(
        "immediately append"
    )
    assert "do not start another reviewer" in creation
    assert "every started reviewer" in cleanup
    assert "every successfully created view" in cleanup
    assert cleanup.index("every started reviewer") < cleanup.index(
        "every successfully created view"
    )
    assert "one bounded non-force cleanup attempt" in cleanup
    assert cleanup.index("one bounded non-force cleanup attempt") < cleanup.index(
        "stop for user intervention"
    )
    assert "do not reset" in cleanup and "do not delete" in cleanup


def test_detached_reviewer_views_empirically_exclude_controller_review_state(
    git_repo, tmp_path
):
    peer_state = git_repo / ".review/inbox/round-1"
    peer_state.mkdir(parents=True)
    (peer_state / "A.json").write_text('{"peer":"A"}\n', encoding="utf-8")
    (peer_state / "B.json").write_text('{"peer":"B"}\n', encoding="utf-8")
    head = subprocess.run(
        ["/usr/bin/git", "-C", str(git_repo), "rev-parse", "HEAD"],
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    root = tmp_path / "reviewer-views"
    root.mkdir(mode=0o700)
    views = [root / reviewer for reviewer in "ABC"]
    try:
        for view in views:
            subprocess.run(
                [
                    "/usr/bin/git",
                    "-C",
                    str(git_repo),
                    "worktree",
                    "add",
                    "--detach",
                    str(view),
                    head,
                ],
                text=True,
                capture_output=True,
                check=True,
            )
            view_head = subprocess.run(
                ["/usr/bin/git", "-C", str(view), "rev-parse", "HEAD"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip()
            status = subprocess.run(
                ["/usr/bin/git", "-C", str(view), "status", "--porcelain", "-uall"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout
            assert view_head == head
            assert status == ""
            assert not (view / ".review").exists()
            assert not any(view.rglob("A.json"))
            assert not any(view.rglob("B.json"))
    finally:
        for view in views:
            if view.exists():
                subprocess.run(
                    [
                        "/usr/bin/git",
                        "-C",
                        str(git_repo),
                        "worktree",
                        "remove",
                        str(view),
                    ],
                    text=True,
                    capture_output=True,
                    check=True,
                )
    assert stat_mode(root) == 0o700


def stat_mode(path: Path) -> int:
    return os.stat(path).st_mode & 0o777


def test_skill_enforces_fix_rebuttal_boundaries_and_three_round_stop():
    skill = controller()
    for token in (
        "Reviewer A",
        "Reviewer B",
        "Reviewer C",
        "parallel",
        "peer",
        "최대 3",
        "CRITICAL",
        "HIGH",
        "new dependency",
        "secret",
    ):
        assert token in skill
    assert "fixed" in skill and "rebutted" in skill
    assert "originating reviewer" in skill


def test_each_reviewer_prompt_is_read_only_self_contained_and_exactly_bounded():
    expected_mandates = {
        "references/reviewer-a.md": ("correctness", "security"),
        "references/reviewer-b.md": ("execution", "primary entry path"),
        "references/reviewer-c.md": ("irreversible", "scope"),
    }
    for name, mandates in expected_mandates.items():
        body = text(name)
        assert "read-only" in body
        assert "report-schema.md 없이도" in body
        assert "128 KiB" in body
        assert "8 KiB" in body
        assert "4 KiB" in body
        assert "128 findings" in body
        assert "128 executions" in body
        assert all(f'"{key}"' in body for key in REPORT_KEYS)
        assert all(mandate in body for mandate in mandates)


def test_skill_submits_and_seals_each_terminal_report_before_finalize():
    steps = numbered_steps(controller())
    for token in (
        "submit-report --reviewer X",
        "validate-report --reviewer",
        "--source stored",
        "exact bytes",
        "sealed receipt",
        "0600",
        "current-user-owned",
        "regular",
        "non-symlink",
        "raw_sha256",
    ):
        assert token in steps[6] or token in steps[7]
    assert steps[6].index("exact bytes") < steps[6].index("submit-report --reviewer X")
    assert steps[6].index("submit-report --reviewer X") < steps[6].index("sealed receipt")
    assert steps[7].index("validate-report") < steps[7].index('cli.py" finalize')
    assert "immediately run `validate-report" not in steps[6]
    assert "validate-report" in steps[7]
    assert steps[6].count("validate-report") == 0
    assert "do not call `finalize`" in steps[7]


def test_skill_takes_claude_reviewer_bytes_from_the_transcript_not_the_notification():
    """A completion notification escapes text for display, so its bytes never match the reply."""
    step = numbered_steps(controller())[6]
    command = f"{CLI} reviewer-response --runtime claude"
    assert command in step
    assert step.index("controller-private file") < step.index(command)
    assert step.index(command) < step.index("submit-report --reviewer X")
    assert "completion notification" in step
    assert "first reply after the controller's latest request" in step
    assert "without a new request is not a new terminal response" in step
    assert "rerun it once" in step
    assert "RESPONSE_PENDING" in step and "integrity stop" in step
    readme = " ".join((REPOSITORY_ROOT / "hooks" / "README.md").read_text(encoding="utf-8").split())
    assert "reviewer-response --runtime claude" in readme


def test_skill_takes_codex_reviewer_bytes_from_the_controller_rollout():
    """A Codex controller would have to retype the answer; its own rollout holds the bytes it received."""
    steps = numbered_steps(controller())
    step = steps[6]
    command = f"{CLI} reviewer-response --runtime codex"
    assert command in step
    assert step.index("controller-private file") < step.index(command)
    assert step.index(command) < step.index("submit-report --reviewer X")
    assert "printenv CODEX_THREAD_ID" in step and "--thread-id" in step
    assert "$CODEX_HOME/sessions/" in step
    # A follow-up can be answered by the reviewer's running turn, ahead of its own answer.
    assert "send a follow-up only after the previous answer has been extracted and rejected" in step
    # An agent-id follow-up is not attributable to one reviewer, so the extractor refuses it.
    assert "address it to the reviewer's task name, never its agent id" in step
    assert "or as the `/root/<name>` path that `spawn_agent` returns" in step
    assert "`RESPONSE_REVIEWER_FAILED`" in step
    assert "supported terminal `REVIEWER_FAILED` outcome" in step
    assert "not to start subagents or background work" in steps[5]
    readme = " ".join((REPOSITORY_ROOT / "hooks" / "README.md").read_text(encoding="utf-8").split())
    assert "reviewer-response --runtime codex" in readme


def test_skill_recovery_takes_reviewer_bytes_with_reviewer_response():
    """Recovery seals the same bytes as step 6, so it must not fall back to the notification or retyping."""
    recovery = controller().split("## Pending-round report recovery", 1)[1].split("\n## ", 1)[0]
    bullet = next(line for line in recovery.splitlines() if line.startswith("- Apply the step 6 retry policy"))
    assert "`reviewer-response --runtime claude`" in bullet
    assert "`reviewer-response --runtime codex`" in bullet
    assert "never from a completion notification or by retyping" in bullet
    assert bullet.index("reviewer-response") < bullet.index("submit-report --reviewer X")


def test_skill_binds_reviewer_b_executions_to_helper_captures():
    """A fresh B execution counts only when the installed helper recorded it, on either runtime."""
    skill = controller()
    steps = numbered_steps(skill)
    assert (
        "On either runtime, before dispatching Reviewer B, create its capture store with `mktemp -d` outside "
        "`VIEW_ROOT`"
    ) in steps[5]
    assert "a fresh replacement B gets a fresh store, and a same-handle retry keeps its store" in steps[5]
    step = steps[6]
    assert "For reviewer B also pass `--captures` with that B's capture store" in step
    assert step.index("submit-report --reviewer X") < step.index("also pass `--captures`")
    for code in (
        "EXECUTION_UNATTESTED", "CAPTURE_STORE_UNSAFE",
        "SUBMISSION_CAPTURES_REQUIRED", "SUBMISSION_CAPTURES_UNEXPECTED",
    ):
        assert f"`{code}`" in step
    assert "Never pass it for another role." in step
    pending = "o not move the installed runtime while a round is pending in any repository on either runtime"
    assert pending in step
    assert pending.replace("runtime while", "runtime or skill while") in text("SKILL.md")
    assert "`CAPTURE_SHA256_PLACEHOLDER`, and `EXECUTION_UNATTESTED`" in skill
    recovery = skill.split("## Pending-round report recovery", 1)[1].split("\n## ", 1)[0]
    assert "with step 6's `--captures` for reviewer B" in recovery
    reviewer_b = " ".join(text("references/reviewer-b.md").split())
    assert f"{CLI} capture-run --store '<capture store>' --cwd '<your view>' --command '<command>'" in reviewer_b
    assert "at most 480; keep your shell tool's timeout longer" in reviewer_b
    assert "the printed excerpts are leading slices a report accepts" in reviewer_b
    assert "Set `truncated` to false only when your excerpts are the whole recorded output" in reviewer_b
    assert "soon after its captured output passes 64 MiB" in reviewer_b
    assert "with `truncated` true unless they are the whole recorded output" in step
    assert "it cannot stop a same-user process that writes a record into the store directly" in step
    assert "Copy `command`, `exit_code` and `capture_sha256` unchanged" in reviewer_b
    assert "such as this prompt's example, matches nothing" in reviewer_b
    assert "Keep `--cwd` your view; to work elsewhere, such as a merge-base copy, put `cd` inside the command" in reviewer_b
    schema = " ".join(text("references/report-schema.md").split())
    assert "The last three are submission admission rules" in schema
    assert "must match one capture the installed `capture-run` helper recorded for the bound HEAD" in schema
    readme = " ".join((REPOSITORY_ROOT / "hooks" / "README.md").read_text(encoding="utf-8").split())
    assert "On either runtime, for reviewer B also pass `submit-report` `--captures <store>`" in readme


def test_claude_reviewer_b_always_runs_at_high_effort():
    """The rule stands in the Claude part of the dispatch step and covers every way B is started."""
    dispatch = numbered_steps(controller())[5]
    claude = dispatch.split("On Claude use native `Agent` calls.", 1)[1].split("On Codex use native", 1)[0]
    assert 'Pass `effort: "high"` in every `Agent` call that starts Reviewer B' in claude
    assert "including a fresh replacement and a pending-round resume" in claude
    assert "unless the user names another effort for this round" in claude
    assert "Leave `effort` out for Reviewers A and C" in claude


def test_codex_reviewers_a_and_b_always_run_at_xhigh_effort():
    """The rule stands in the Codex part of the dispatch step; the named role carries the same effort itself."""
    codex = numbered_steps(controller())[5].split("On Codex use native `collaboration.spawn_agent` calls", 1)[1]
    assert 'Pass `reasoning_effort="xhigh"` in every `spawn_agent` call that starts Reviewer A or B' in codex
    assert "including a fresh replacement and a pending-round resume" in codex
    assert "unless the user names another effort for this round" in codex
    assert "Leave `reasoning_effort` out for Reviewer C" in codex
    assert "omit the model and `reasoning_effort` overrides so the role supplies the verified policy model and `xhigh`" in codex
    assert "and that its file sets `model_reasoning_effort = \"xhigh\"`. In that case" in codex
    assert "B keeps the role's `xhigh` even when the user names another effort for this round, so say that to the user before begin" in codex


def test_codex_reviewer_b_runs_the_capture_helper_like_a_claude_one():
    """No Codex exception remains, B gets no role that competes with the helper, and B reads its line whole."""
    skill = controller()
    for retired in (
        "Codex reviewers do not run the helper yet", "pending Claude round", "On Claude, for reviewer B",
        "Claude reviewer B", "resumed Claude B", "On Claude, before dispatching Reviewer B",
    ):
        assert retired not in skill
    codex = numbered_steps(skill)[5].split("On Codex use native `collaboration.spawn_agent` calls", 1)[1]
    assert (
        "When role selection is optional, spawn Reviewer B with no agent role."
    ) in codex
    assert "native dispatch surface exposes the installed `tribunal-reviewer-b` role" in codex
    assert "its fixed model matches the policy-selected B model" in codex
    assert "stop before begin" in codex
    reviewer_b = " ".join(text("references/reviewer-b.md").split())
    assert "In a Claude round" not in reviewer_b and "Bash tool" not in reviewer_b
    assert (
        "Read that line whole: when your shell tool takes an output limit, such as `max_output_tokens`, set it "
        "high enough for the line, and when the shown output marks part of it as cut, run the helper again with a "
        "higher limit instead of copying cut text."
    ) in reviewer_b
    schema = " ".join(text("references/report-schema.md").split())
    assert "in a Claude round" not in schema
    readme = " ".join((REPOSITORY_ROOT / "hooks" / "README.md").read_text(encoding="utf-8").split())
    assert "For reviewer B on Claude" not in readme


def test_skill_bounds_the_capture_environment_and_keeps_tracked_capture_stores():
    """The capture boundary names the helper's environment; each B store is tracked and kept."""
    skill = controller()
    steps = numbered_steps(skill)
    assert "record its exact path with B's view in `CREATED_VIEWS`" in steps[5]
    assert "Keep every capture store, owner-only, until the system cleans its temporary directory" in steps[5]
    for reason in (
        "the controller never deletes recursively",
        "the evidence for diagnosing an `EXECUTION_UNATTESTED` rejection",
        "at most 512 records of at most 16 MiB each",
    ):
        assert reason in steps[5]
    assert (
        "or one that runs the helper with an exported environment, such as `PATH`, an exported function or "
        "`BASH_ENV`, that changes what a recorded command does, because a record does not bind the environment"
    ) in steps[6]
    recovery = skill.split("## Pending-round report recovery", 1)[1].split("\n## ", 1)[0]
    assert "A resumed B keeps the capture store recorded with that view." in recovery
    assert "for reviewer B, naming the capture store recorded with its view" in recovery
    schema = " ".join(text("references/report-schema.md").split())
    assert (
        "not a same-user process that writes the store directly or that changes what a recorded command does "
        "through the exported environment the helper runs it in"
    ) in schema
    readme = " ".join((REPOSITORY_ROOT / "hooks" / "README.md").read_text(encoding="utf-8").split())
    assert (
        "or that changes what a recorded command does through the exported environment the helper runs it in "
        "(`PATH`, exported functions, `BASH_ENV`), is not stopped"
    ) in readme
    reviewer_b = " ".join(text("references/reviewer-b.md").split())
    assert (
        "The helper runs it with `/bin/bash -c` in the exported environment it inherits, so a function or alias "
        "that exists only in your shell tool's own shell, such as a `grep` wrapper, does not apply there"
    ) in reviewer_b


def test_reviewer_b_quotes_the_end_of_a_long_output_from_the_helper():
    """B cites a long output's end from the helper's tail excerpt, not from a shell wrapper it composes."""
    reviewer_b = " ".join(text("references/reviewer-b.md").split())
    assert (
        "prints `command`, `exit_code`, `timed_out`, `capture_sha256`, `stdout_excerpt`, `stderr_excerpt`, "
        "`truncated`, `stdout_tail_excerpt` and `stderr_tail_excerpt` as one JSON line"
    ) in reviewer_b
    assert (
        "They show only the start of a long output. To quote its end, such as a test summary, use "
        "`stdout_tail_excerpt` or `stderr_tail_excerpt`: the last lines of that stream, starting at a line, which "
        "the helper prints only when it recorded the whole stream and its end differs from the whole, and leaves "
        "empty otherwise; for output over 1 MiB a stream is not recorded whole, so choose a quieter command, such "
        "as a test runner's quiet mode. Put a tail value in the execution's `stdout_excerpt` or `stderr_excerpt` "
        "and set `truncated` to true. An execution has only its seven fields, so never copy `timed_out` or a "
        "`*_tail_excerpt` key into it; to cite both the start and the end of one output, report two executions "
        "with different `id`s that copy the same `command`, `exit_code` and `capture_sha256`."
    ) in reviewer_b
    for wrapper in ("| tail -n", "mktemp -d) &&", "PIPESTATUS", "set -o pipefail"):
        assert wrapper not in reviewer_b


def test_skill_records_every_required_telemetry_stage_without_making_it_a_gate():
    skill = controller()
    for stage in (
        "snapshot_preflight",
        "view_create",
        "reviewer_dispatch_wait",
        "reviewer_total",
        "report_store",
        "report_validation",
        "finalize",
        "view_cleanup",
        "recovery_retry",
    ):
        assert stage in skill
    assert "telemetry" in skill and "does not change" in skill


def test_skill_gives_the_report_store_span_to_the_submit_report_runtime():
    skill = controller()
    steps = numbered_steps(skill)
    submit = "submit-report --reviewer X --run-id \"$RUN_ID\" --attempt \"$ATTEMPT\""
    assert submit in steps[6]
    assert "Record a `report_store` telemetry span" not in steps[6]
    assert "records its own `report_store` span" in steps[6]
    lifecycle = skill.split("## Telemetry lifecycle", 1)[1]
    assert "`snapshot_preflight` is owned by `begin`." in lifecycle
    assert "`report_store` is owned by `submit-report`" in lifecycle
    # The request ordinal, not the persisted cumulative count, stays the source.
    assert "and `report_store`; it is not the persisted cumulative `attempt_count`" in lifecycle
    assert "--stage report_store" not in skill


def test_skill_failure_order_preserves_peer_privacy_and_cleanup():
    steps = numbered_steps(controller())
    failure = steps[6]
    assert "peer output/status" in failure
    assert "already-started peer" in failure
    assert "do not cancel or disturb an already-started peer" in failure
    assert "do not call `finalize`" in failure
    assert "non-force cleanup" in failure
    assert "known terminal" in failure and "exact view identity" in failure
    assert failure.index("known terminal") < failure.index("cleanup refusal")


def test_every_report_contract_matches_the_decoded_text_parser_boundary():
    for name in REFERENCES:
        body = text(name)
        for token in (
            "stdout_excerpt",
            "stderr_excerpt",
            "LF",
            "TAB",
            "only",
            "CR",
            "NUL",
            "ESC",
            "do not trim",
            "do not reserialize",
        ):
            assert token in body, f"{name} omits decoded-text rule: {token}"
    assert "strict parser is authoritative" in text("references/report-schema.md")


def test_approved_design_and_plan_use_the_same_decoded_text_contract():
    documents = (
        REPOSITORY_ROOT
        / "docs/superpowers/specs/2026-09-01-pre-pr-adversarial-tribunal-design.md",
        REPOSITORY_ROOT
        / "docs/superpowers/plans/2026-09-01-pre-pr-adversarial-tribunal.md",
    )
    for document in documents:
        body = document.read_text(encoding="utf-8")
        for token in ("JSON-decoded string", "NFC", "`Cc`", "`Cs`", "LF", "TAB"):
            assert token in body, f"{document.name} omits decoded-text rule: {token}"


def pending_recovery_contract() -> str:
    skill = controller()
    recovery = re.search(
        r"<!-- pending-recovery-contract -->(.*?)"
        r"<!-- pending-recovery-contract-end -->",
        skill,
        re.DOTALL,
    )
    assert recovery is not None
    return recovery.group(1)


def test_pending_recovery_dispatches_only_pending_slots_and_never_replaces_sealed():
    body = pending_recovery_contract()
    for token in (
        "explicit user intervention",
        "status",
        "verdict_schema",
        "migrate-legacy-pending",
        "migrate-v2-pending",
        "in_progress",
        "same bound snapshot",
        "do not run `begin`",
        "do not reset",
        "do not delete `.review`",
        "dispatch only reviewers whose slot is `pending`",
        "never rerun or replace a `sealed` slot",
        "submit-report --reviewer X",
        "snapshot changed",
    ):
        assert token.lower() in body.lower()
    assert re.search(r"fresh rerun.{0,120}A, B, and C", body, re.DOTALL) is None
    assert "store-report --reviewer" not in body


def test_pending_recovery_submits_exactly_as_step_six_does():
    """Composing both normative blocks must still record one `report_store` span."""
    body = pending_recovery_contract()
    submit = 'submit-report --reviewer X --run-id "$RUN_ID" --attempt "$ATTEMPT"'
    assert submit in body
    assert submit in numbered_steps(controller())[6]
    assert re.search(r"submit-report --reviewer X(?! --run-id)", body) is None


def test_hooks_readme_agrees_that_submit_report_owns_the_store_span():
    """The runtime's own telemetry contract must not re-assign `report_store` to the controller."""
    readme = " ".join((REPOSITORY_ROOT / "hooks" / "README.md").read_text(encoding="utf-8").split())
    surrounded = re.search(r"Other spans surround their operations:(.*?)\.", readme)
    assert surrounded is not None and "report_store" not in surrounded.group(1)
    assert "`submit-report` records that span itself" in readme


def test_every_controller_spec_agrees_on_the_submit_report_invocation():
    """Four normative specs name this command; a flagless one silently records no span."""
    flags = '--run-id "$RUN_ID" --attempt "$ATTEMPT"'
    skill = controller()
    schema = text("references/report-schema.md")
    readme = " ".join((REPOSITORY_ROOT / "hooks" / "README.md").read_text(encoding="utf-8").split())
    assert f"submit-report --reviewer X {flags}" in numbered_steps(skill)[6]
    assert f"submit-report --reviewer X {flags}" in pending_recovery_contract()
    assert f"submit-report --reviewer A {flags}" in schema
    assert f"submit-report --reviewer A|B|C {flags}" in readme
    for spec in (skill, schema, readme):
        assert re.search(r"submit-report --reviewer [A-Z|]+(?![A-Z|])(?! --run-id)", spec) is None


def test_pending_recovery_uses_status_driven_command_sequence():
    body = pending_recovery_contract()
    status = "status"
    legacy_migration = "migrate-legacy-pending"
    v2_migration = "migrate-v2-pending"
    context = "context --reviewer X"
    dispatch = "dispatch only reviewers whose slot is `pending`"
    submit = "submit-report --reviewer X"
    validation = "validate-report --reviewer X --source stored"
    finalize = "finalize"
    assert body.index(status) < body.index(legacy_migration)
    assert body.index(legacy_migration) < body.index(v2_migration)
    assert body.index(v2_migration) < body.index(context)
    assert body.index(context) < body.index(dispatch)
    assert body.index(dispatch) < body.index(submit)
    assert body.index(submit) < body.index(validation)
    assert body.index(validation) < body.rindex(finalize)
    assert "verdict_schema == 1" in body
    assert "verdict_schema == 2" in body
    assert "verdict_schema == 3" in body
    assert "verdict_schema == 4" in body
    assert "verdict_schema == 5" in body
    assert "reviewer/subset" in body


def test_pending_recovery_documents_exact_migration_route_by_schema():
    assert "under the installed current report contract" in pending_recovery_contract()
    assert "current contract 5" not in pending_recovery_contract()
    migration_command_by_schema = {}
    for line in pending_recovery_contract().splitlines():
        match = re.match(r"- If `verdict_schema == ([12345])`, (.*)", line)
        if match is None:
            continue
        command = re.search(r"run `([^`]+)`", match.group(2))
        migration_command_by_schema[int(match.group(1))] = (
            command.group(1) if command is not None else None
        )
    assert migration_command_by_schema == {
        1: "migrate-legacy-pending",
        2: "migrate-v2-pending",
        3: None,
        4: None,
        5: None,
    }


def test_operational_failure_policy_does_not_weaken_the_gate():
    skill = controller()
    for token in (
        "format-only retry",
        "same reviewer handle",
        "same-role fresh replacement",
        "ATTEMPTS_THIS_INVOCATION[X]",
        "maximum 3 attempts",
        "REVIEWER_UNAVAILABLE",
        "never pass with an unsealed active slot",
        "DISPATCH_FAILED",
        "REVIEWER_FAILED",
        "REVIEWER_TIMEOUT",
    ):
        assert token in skill
    assert "CRITICAL" in skill and "HIGH" in skill
    assert "persisted attempt_count is cumulative" in skill
    assert "wait-interface timeout" in skill
    assert "still-running handle" in skill
    assert "do not call `record-failure`" in skill


def test_observation_and_terminal_cleanup_failures_are_warnings_only():
    skill = controller()
    for token in (
        "telemetry failure is an observation warning",
        "terminal cleanup refusal does not change the verdict",
        "uncertain reviewer process",
        "uncertain worktree identity",
        "uncertain ownership",
        "changed bytes",
        "changed contract",
    ):
        assert token in skill


def test_auto_run_reference_defines_stopped_pending_recovery_boundary():
    reference = text("references/auto-run.md")
    for token in (
        "auto-run-successor-preview",
        "auto-run-successor-grant",
        "후속 심사 승인",
        "existing `.review/lock`",
        "carries every",
        "PR gate stays closed",
        "fail closed",
        "fresh reviewer",
        "nominally different branch",
    ):
        assert token in reference


def test_auto_run_reference_defines_the_same_commit_restart():
    reference = text("references/auto-run.md")
    section = reference.split("### Restarting on the same commit", 1)[1].split("\n### ", 1)[0]
    for token in (
        "같은 커밋 후속 심사 승인",
        "same_head",
        "unsealed_reviewers",
        "rejected_answers",
        "`unverified` claim",
        "AUTO_RUN_SUCCESSOR_SAME_HEAD_BLOCKED",
        "AUTO_RUN_SUCCESSOR_REPORT_UNSEALED",
        "AUTO_RUN_NO_PROGRESS",
        "consumes one round",
        "reviewer-response",
        "number of findings",
        "before asking",
        "unconfirmed_fixes",
        "`refuted` or `unverified` claim",
        "ATTEMPT_EVIDENCE_UNSAFE",
        "finish the stopped round",
    ):
        assert token in section


def test_report_reference_documents_v5_shapes_and_real_controller_commands():
    schema = text("references/report-schema.md")
    status = json_example(schema, "v5-status")
    assert {
        "round", "gate_status", "blocking_count", "verdict_path",
        "verdict_schema", "reviewers", "active_reviewers",
    }.issubset(status)
    assert status["verdict_schema"] == 5
    assert status["active_reviewers"] == ["A", "B"]
    assert status['reviewers']['A']['report_contract_version'] == REPORT_TEXT_CONTRACT_VERSION
    assert status["reviewers"]["A"]["state"] == "sealed"
    assert set(status["reviewers"]["A"]) == {
        "state", "attempt_count", "last_error", "raw_sha256",
        "context_sha256", "report_contract_version", "provenance",
    }
    assert set(status["reviewers"]["B"]) == {
        "state", "attempt_count", "last_error",
    }

    receipt = json_example(schema, "v5-submit-receipt")
    assert set(receipt) == {
        "reviewer", "round", "state", "raw_sha256", "context_sha256",
        "report_contract_version", "attempt", "provenance",
    }
    assert receipt["state"] == "sealed"
    assert receipt['report_contract_version'] == REPORT_TEXT_CONTRACT_VERSION

    match = re.search(
        r"<!-- controller-command-examples -->(.*?)"
        r"<!-- controller-command-examples-end -->",
        schema,
        re.DOTALL,
    )
    assert match is not None
    commands = [
        shlex.split(command)
        for command in re.findall(r"`((?:status|context|submit-report|record-failure|"
                                   r"migrate-legacy-pending|migrate-v2-pending|"
                                   r"validate-report|finalize)[^`]*)`",
                                   match.group(1))
    ]
    parsed = [cli._parser().parse_args(command) for command in commands]
    by_command = {arguments.command for arguments in parsed}
    assert by_command == {
        "status", "context", "submit-report", "record-failure",
        "migrate-legacy-pending", "migrate-v2-pending", "validate-report", "finalize",
    }
    reasons = {
        arguments.reason for arguments in parsed
        if arguments.command == "record-failure"
    }
    assert reasons == {"DISPATCH_FAILED", "REVIEWER_FAILED", "REVIEWER_TIMEOUT"}


def test_report_reference_documents_internal_v5_lifecycle_identity():
    stored_verdict = json_example(
        text("references/report-schema.md"), "v5-stored-verdict",
    )
    assert stored_verdict["schema"] == 5
    assert stored_verdict['evidence_contract'] == 2
    assert stored_verdict['evidence_binding'] is None
    assert stored_verdict['evidence_fallback_reason'] is None
    assert re.fullmatch(r"[0-9a-f]{32}", stored_verdict["lifecycle_id"])


def test_docs_separate_retryable_formats_operations_integrity_and_warnings():
    for body in (text(ROUND), text("references/report-schema.md")):
        format_start = body.index("Format failures")
        operation_start = body.index("Operational failures")
        warning_start = body.index("Observation warnings")
        integrity_start = body.index("Integrity stops")
        assert format_start < operation_start < warning_start < integrity_start
        for code in ("JSON_INVALID", "REPORT_TOO_LARGE", "TEXT_INVALID", "REVIEW_BUDGET_EXCEEDED"):
            assert code in body[format_start:operation_start]
        for code in ("DISPATCH_FAILED", "REVIEWER_FAILED", "REVIEWER_TIMEOUT"):
            assert code in body[operation_start:warning_start]


def test_operator_telemetry_command_examples_parse_through_the_cli_contract():
    operator = (REPOSITORY_ROOT / "hooks" / "README.md").read_text(encoding="utf-8")
    match = re.search(
        r"<!-- telemetry-command-examples -->(.*?)"
        r"<!-- telemetry-command-examples-end -->",
        operator,
        re.DOTALL,
    )
    assert match is not None
    commands = [
        line.strip()
        for line in match.group(1).splitlines()
        if line.strip().startswith("/usr/bin/python3")
    ]
    parsed = [
        cli._parser().parse_args(shlex.split(command.removeprefix(CLI).strip()))
        for command in commands
    ]
    by_command = {}
    for arguments in parsed:
        by_command.setdefault(arguments.command, []).append(arguments)

    start = by_command["telemetry-start"][0]
    assert (start.stage, start.reviewer, start.attempt) == ("reviewer_total", "A", 1)
    assert any(
        item.outcome == "success" and item.reason_code is None
        for item in by_command["telemetry-finish"]
    )
    for outcome in ("failure", "timeout", "incomplete", "clock_anomaly"):
        assert any(
            item.outcome == outcome and item.reason_code is not None
            for item in (*by_command["telemetry-finish"], *by_command["telemetry-close"])
        )
    assert by_command["telemetry-recover"][0].run_id == "$RUN_ID"
    assert by_command["telemetry-summary"][0].run_id == "$RUN_ID"


def telemetry_lifecycle_commands():
    match = re.search(
        r"<!-- telemetry-lifecycle-commands -->(.*?)"
        r"<!-- telemetry-lifecycle-commands-end -->",
        controller(), re.DOTALL,
    )
    assert match is not None, "missing executable telemetry lifecycle contract"
    commands = {}
    for line in match.group(1).splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 3 and "`telemetry-" in cells[2]:
            key = (cells[0].strip("`"), cells[1].strip("`"))
            assert key not in commands
            commands[key] = [shlex.split(value) for value in re.findall(r"`(telemetry-[^`]+)`", cells[2])]
    return commands


def run_lifecycle_commands(monkeypatch, capsys, variables, commands, second):
    results = []
    for arguments in commands:
        expanded = [variables.get(item, item) for item in arguments]
        # The executable CLI parser, not a second argument schema, owns usage.
        cli._parser().parse_args(expanded)
        result = cli.main(
            expanded,
            wall_clock=lambda: f"2026-09-09T00:00:{second:02d}Z",
            monotonic_ns=lambda: second * 1_000_000_000,
        )
        captured = capsys.readouterr()
        assert (result, captured.err) == (0, "")
        payload = json.loads(captured.out)
        if arguments[0] == "begin":
            variables["$RUN_ID"] = payload["telemetry"]["run_id"]
        elif arguments[0] == "telemetry-start":
            slot = {
                "reviewer_dispatch_wait": "$DISPATCH_SPAN_ID",
                "reviewer_total": "$TOTAL_SPAN_ID",
                "recovery_retry": "$RETRY_SPAN_ID",
            }[payload["stage"]]
            variables[slot] = payload["span_id"]
        results.append(payload)
    return results


@pytest.mark.parametrize(("signal", "total_ms"), (("accepted", 5000), ("unavailable", 7000)))
def test_skill_dispatch_lifecycle_measures_observed_boundaries(git_repo, monkeypatch, capsys, signal, total_ms):
    commands = telemetry_lifecycle_commands()
    monkeypatch.chdir(git_repo)
    variables = {"$REVIEWER": "A", "$ATTEMPT": "1"}
    run = lambda rows, second: run_lifecycle_commands(monkeypatch, capsys, variables, rows, second)
    run([["begin", "--base", "master", "--runtime", "codex", "--round", "1"]], 0)
    before = (git_repo / ".review/verdict.json").read_bytes()
    run(commands[signal, "dispatch_request"], 1)
    if signal == "accepted":
        run(commands[signal, "dispatch_accepted"], 3)
    run(commands[signal, "terminal_response"], 8)
    run(commands["exit", "success"], 9)
    stored = read_ledger(git_repo).runs[0]
    totals = [span for span in stored.spans if span.stage.value == "reviewer_total"]
    dispatches = [span for span in stored.spans if span.stage.value == "reviewer_dispatch_wait"]
    assert len(totals) == len(dispatches) == 1
    assert totals[0].duration_ms == total_ms
    assert totals[0].attempt == 1 and totals[0].outcome.value == "success"
    if signal == "unavailable":
        assert (dispatches[0].outcome.value, dispatches[0].reason_code, dispatches[0].duration_ms) == (
            "incomplete", "RUNTIME_SIGNAL_UNAVAILABLE", 7000,
        )
    else:
        assert (dispatches[0].outcome.value, dispatches[0].reason_code, dispatches[0].duration_ms) == (
            "success", None, 2000,
        )
    assert stored.outcome.value == "success"
    assert all(span.outcome is not None for span in stored.spans)
    assert (git_repo / ".review/verdict.json").read_bytes() == before


@pytest.mark.parametrize(("outcome", "reason"), (
    ("failure", "REPORT_SCHEMA_INVALID"),
    ("timeout", "REVIEWER_TIMEOUT"),
    ("incomplete", "CONTROLLER_INTERRUPTED"),
))
def test_skill_interrupted_lifecycle_recovers_then_closes_without_changing_gate(
    git_repo, monkeypatch, capsys, outcome, reason,
):
    commands = telemetry_lifecycle_commands()
    monkeypatch.chdir(git_repo)
    variables = {"$REVIEWER": "A", "$ATTEMPT": "1", "$RETRY_ATTEMPT": "1", "$PRIMARY_CODE": reason}
    run = lambda rows, second: run_lifecycle_commands(monkeypatch, capsys, variables, rows, second)
    run([["begin", "--base", "master", "--runtime", "codex", "--round", "1"]], 0)
    before = (git_repo / ".review/verdict.json").read_bytes()
    run(commands["recovery", "retry_start"], 0)
    run(commands["unavailable", "dispatch_request"], 1)
    recovered = run(commands["recovery", "interrupted"], 4)
    assert recovered == [{"run_id": variables["$RUN_ID"], "recovered_count": 3}]
    variables["$RETRY_ATTEMPT"] = "2"
    run(commands["recovery", "retry_start"], 5)
    run(commands["recovery", "retry_terminal"], 6)
    run(commands["exit", outcome], 7)
    stored = read_ledger(git_repo).runs[0]
    assert (stored.outcome.value, stored.reason_code) == (outcome, reason)
    assert all(span.outcome is not None for span in stored.spans)
    retries = [span for span in stored.spans if span.stage.value == "recovery_retry"]
    assert [(span.attempt, span.outcome.value) for span in retries] == [(1, "incomplete"), (2, "success")]
    assert (git_repo / ".review/verdict.json").read_bytes() == before


def test_empirical_reviewer_forbids_unsupported_claims_and_requires_capture_fields():
    reviewer = text("references/reviewer-b.md")
    for token in (
        "Inference alone",
        "command",
        "exit_code",
        "stdout_excerpt",
        "stderr_excerpt",
        "capture_sha256",
        "truncated",
        "unverified",
        "REFUTED_CLAIM_REQUIRES_BLOCKER",
    ):
        assert token in reviewer


def test_reviewer_b_selects_required_claims_and_returns_terminal_budget_report():
    reviewer = text("references/reviewer-b.md")
    ordered_sources = (
        "issue or approved completion conditions",
        "externally observable behavior",
        "security, data loss, permission",
        "quantitative outcome claims",
    )
    positions = [reviewer.index(source) for source in ordered_sources]
    assert positions == sorted(positions)
    for token in (
        "review_budget", "risk floor", "not the user's 0/50/100 intensity",
        "evidence-bundle", "BUDGET_EXHAUSTED:", "status: \"complete\"",
        "coverage.complete: true", "VERIFICATION_INCOMPLETE",
        "REVIEW_BUDGET_EXCEEDED", "native_tool_calls", "32", "40",
        "top-level native tool call",
    ):
        assert token in reviewer

    example = json_example(reviewer, "standalone-complete-report")
    example["executions"] = []
    example["claims"][0].update(
        result="unverified", execution_ids=[],
        reason="BUDGET_EXHAUSTED: fresh-execution cap",
    )
    parsed = parse_reviewer_report(
        json.dumps(example).encode(), expected_reviewer=Reviewer.B,
        expected_round=1, snapshot=SNAPSHOT,
    )
    assert parsed.claims[0].result == "unverified"


def test_reviewer_b_judges_unscoped_self_claims_by_base_to_head_difference():
    reviewer = text("references/reviewer-b.md")
    selection = reviewer[
        reviewer.index("Select required claims in this fixed order"):
        reviewer.index("The projected `review_budget`")
    ]
    for token in (
        "does not name its scope",
        "do not make it a required claim and do not refute it",
        "Classify by the literal text", "\"all\" or \"every\" alone is not a scope",
        "outside this rule; select and judge it exactly as before",
        "merge_base_sha", "base-to-head difference", "mktemp -d",
        "never write inside the view", "(advisory ID, package)",
        "a new installed path or node, a transitive-to-direct change, "
        "or a dev-only-to-production change",
        "introduces or worsens", "neither a refutation nor a blocker",
        "at most a `MEDIUM` finding citing the base and head executions",
        "does not limit refutation of source (1) conditions or of scoped claims",
    ):
        assert token in selection


def test_documented_report_and_decision_examples_pass_the_real_strict_parsers():
    schema = text("references/report-schema.md")
    for label, reviewer in (
        ("valid-reviewer-a", Reviewer.A),
        ("valid-reviewer-b", Reviewer.B),
        ("valid-reviewer-c", Reviewer.C),
    ):
        value = json_example(schema, label)
        expected_keys = REPORT_KEYS | ({"coverage"} if reviewer is Reviewer.B else set())
        assert set(value) == expected_keys
        parsed = parse_reviewer_report(
            json.dumps(value).encode(),
            expected_reviewer=reviewer,
            expected_round=1,
            snapshot=SNAPSHOT,
        )
        assert parsed.reviewer is reviewer

    execution_report = json_example(schema, "valid-reviewer-b")
    assert execution_report["executions"][0]["stdout_excerpt"] == "col1\n\t1 passed"
    parsed_execution = parse_reviewer_report(
        json.dumps(execution_report).encode(),
        expected_reviewer=Reviewer.B,
        expected_round=1,
        snapshot=SNAPSHOT,
    )
    assert parsed_execution.executions[0].stdout_excerpt == "col1\n\t1 passed"

    for label in ("valid-fixed-decision", "valid-rebutted-decision"):
        parsed = parse_decisions(
            json.dumps(json_example(schema, label)).encode(),
            prior_blockers=("A-R1-001",),
        )
        assert len(parsed) == 1
        assert parsed[0].disposition == label.removeprefix("valid-").removesuffix("-decision")


def test_each_reviewer_carries_a_standalone_parser_valid_report():
    for name, reviewer, label in (
        ("references/reviewer-a.md", Reviewer.A, "standalone-empty-report"),
        ("references/reviewer-b.md", Reviewer.B, "standalone-complete-report"),
        ("references/reviewer-c.md", Reviewer.C, "standalone-empty-report"),
    ):
        value = json_example(text(name), label)
        parsed = parse_reviewer_report(
            json.dumps(value).encode(),
            expected_reviewer=reviewer,
            expected_round=1,
            snapshot=SNAPSHOT,
        )
        assert parsed.findings == ()
        assert bool(parsed.claims) is (reviewer is Reviewer.B)


def test_findings_may_report_normalized_repository_paths_outside_the_diff():
    for name in (
        "references/reviewer-a.md",
        "references/reviewer-b.md",
        "references/reviewer-c.md",
        "references/report-schema.md",
    ):
        body = text(name)
        assert "outside the diff" in body
        assert "initial_paths" in body
        assert "finding path" in body

    value = json_example(text("references/report-schema.md"), "valid-reviewer-a")
    value["findings"][0]["path"] = "docs/outside-diff.md"
    parsed = parse_reviewer_report(
        json.dumps(value).encode(),
        expected_reviewer=Reviewer.A,
        expected_round=1,
        snapshot=SNAPSHOT,
    )
    assert parsed.findings[0].path == "docs/outside-diff.md"
    assert parsed.findings[0].path not in SNAPSHOT.initial_paths


def test_every_reviewer_role_says_how_to_write_home_paths():
    for name in (
        "references/reviewer-a.md",
        "references/reviewer-b.md",
        "references/reviewer-c.md",
    ):
        body = text(name)
        assert "absolute home paths" in body, name
        assert "`command`" in body, name
        assert "`$HOME`" in body, name
        assert "EVIDENCE_SECRET_DETECTED" in body, name


def test_every_reviewer_role_says_command_is_one_line():
    for name in (
        "references/reviewer-a.md",
        "references/reviewer-b.md",
        "references/reviewer-c.md",
    ):
        body = text(name)
        assert "`TEXT_INVALID`" in body, name
        assert "newline" in body, name
        assert "ANSI-C quoting" in body, name
        assert "Every report text field except" in body, name
        assert "claim `statement`" in body, name
        assert "scratch file" not in body, name


def test_reviewer_b_states_honesty_rules_for_unverified_reasons():
    reviewer_b = " ".join(text("references/reviewer-b.md").split())
    assert "prose-only documentation" in reviewer_b
    assert "is not a primary entry path by itself" in reviewer_b
    assert "Use `BUDGET_EXHAUSTED:` only after you actually reached the soft time stop" in reviewer_b
    assert "state the real counts" in reviewer_b
    assert "an existing in-repository test that you did not run is never `UNAVAILABLE:`" in reviewer_b
    schema = " ".join(text("references/report-schema.md").split())
    assert "never for an in-repository test the reviewer did not run" in schema


def test_cd_prefix_documents_remaining_runtime_shell_trust():
    gate_source = (REPOSITORY_ROOT / "hooks" / "pre_pr_tribunal" / "gate.py").read_text(encoding="utf-8")
    for body in (text(PR_GATE), gate_source):
        flat = " ".join(body.replace("#", " ").replace("`", "").split())
        assert "Remaining trust: the cd form is safe only when the runtime shell's cd is the builtin" in flat
        assert "type -t cd" in flat
        assert "non-exported cd" in flat
        assert "cd alias" in flat


@pytest.mark.parametrize("already_pushed", (False, True))
def test_documented_push_sets_the_upstream_of_the_branch(tmp_path, already_pushed):
    # `gh pr create` needs that setting in a repository with two remotes (#391).
    commands = re.findall(r"`(git push [^`]*)`", controller())
    assert len(commands) == 1, commands
    repository = tmp_path / "repository"
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }

    def run(*arguments):
        return subprocess.run(
            arguments, cwd=repository, env=environment, check=True,
            capture_output=True, text=True,
        ).stdout.strip()

    repository.mkdir()
    run("git", "init", "-q", "-b", "task/x")
    for remote in ("origin", "upstream"):
        run("git", "init", "-q", "--bare", str(tmp_path / remote))
        run("git", "remote", "add", remote, str(tmp_path / remote))
    run(
        "git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
        "commit", "-q", "--allow-empty", "-m", "x",
    )
    if already_pushed:
        run("git", "push", "-q", "origin", "HEAD:refs/heads/task/x")

    run("bash", "-c", f"head_ref=$(git symbolic-ref --quiet HEAD) && {commands[0]}")

    assert run("git", "config", "branch.task/x.remote") == "origin"
    assert run("git", "config", "branch.task/x.merge") == "refs/heads/task/x"
    assert run("git", "rev-parse", "refs/remotes/origin/task/x") == run(
        "git", "rev-parse", "HEAD"
    )


def test_documented_push_waits_for_the_verdict_and_the_owner_check():
    # Step 2 runs before the review, so it must send the push to step 8 (#391).
    step = numbered_steps(controller())[2]
    paragraph = next(part for part in step.split("\n") if "`git push -u " in part)
    before, after = paragraph.split("`git push -u ")
    sentences = before.split(". ")
    assert any("only in step 8" in part and "approval" in part for part in sentences)
    assert any("assert-owner" in part for part in sentences)
    assert any("`git rev-parse HEAD`" in part and "bound HEAD" in part for part in sentences)
    assert "under the same conditions" in after


def test_skill_keeps_the_pr_command_and_says_when_to_read_the_refused_forms():
    step = numbered_steps(controller())[2]
    assert "exactly one unquoted command-local assignment `PATH=/usr/bin:/bin`" in step
    assert "executable `/usr/bin/gh`, and arguments `pr create --base <base>`" in step
    assert "including the comparison of a published PR body, as a script file from the start" in step
    assert "never inside a script" in step
    # The moment to read comes before the file, so that an agent meets it when it is there.
    link = f"[{PR_GATE}]({Path(PR_GATE).name})"
    assert step.count(link) == 1
    sentence = next(part for part in step.split(". ") if link in part)
    before, _ = sentence.split(link)
    assert "another worktree" in before
    assert "refused" in before
    assert "completely" in sentence


def test_refused_forms_stand_only_in_the_pr_gate_reference():
    skill, gate_reference = controller(), text(PR_GATE)
    for reason in (
        "PARSE_ERROR",
        "UNSAFE_PR_CONTEXT",
        "UNMODELED_EXPANSION",
        "UNKNOWN_LAUNCHER",
        "DYNAMIC_SHELL_SCRIPT",
    ):
        assert f"`{reason}`" in gate_reference, reason
        assert reason not in skill, reason
    for rule in (
        "The gate prevents mistakes and does not stop a command that hides what it runs",
        "so never write one",
        "exactly one `cd <abs> && `",
        "The gate then evaluates `<abs>`",
    ):
        assert rule in gate_reference, rule
        assert rule not in skill, rule
    override = skill.split("### Terminal non-pass user override", 1)[1].split("\n## ", 1)[0]
    assert "prefix described in step 2" not in override
    assert f"prefix described in [{PR_GATE}]({Path(PR_GATE).name})" in override
