"""The user may tell a session to carry one task on without step-by-step approval (#361)."""

import json
from pathlib import Path
import re
import subprocess
import sys

import pytest


REPO = Path(__file__).resolve().parents[2]
RULE = "~/.claude/guidance/unattended-run.md"
CONTINUATION_HOOK = REPO / "hooks/general-continuation-hook.py"
REVIEW_HOOK = REPO / "hooks/pre_pr_tribunal/prompt_hook.py"
SKILL = REPO / "skills/pre-pr-tribunal"


def read(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def rule_items() -> dict[int, str]:
    raw = (REPO / "claude-md/guidance/unattended-run.md").read_text(encoding="utf-8")
    parts = re.split(r"(?m)^(\d+)\. ", raw)
    return {int(number): " ".join(body.split()) for number, body in zip(parts[1::2], parts[2::2])}


def run_hook(prompt: str, *command: str) -> str:
    return subprocess.run(
        [sys.executable, *command],
        input=json.dumps({"prompt": prompt}, ensure_ascii=False),
        text=True,
        capture_output=True,
        check=True,
    ).stdout


def continuation(prompt: str) -> str:
    return run_hook(prompt, str(CONTINUATION_HOOK))


def test_rule_starts_at_any_step_and_only_on_the_users_own_explicit_words():
    text = read(REPO / "claude-md/guidance/unattended-run.md")
    items = rule_items()
    assert "at the start of a task or at any later step" in text
    assert "The user's own typed message or dialog answer" in items[1]
    for answer in ("`진행`", "`권장으로`", "`계속`", "a bare `끝까지`"):
        assert answer in items[1][: items[1].index("do not count")]
    assert "never counts" in items[1] and "messages from other sessions" in items[1]
    assert "The current task only" in items[2]
    assert "The next task asks step by step again" in items[2]
    assert "a user stop always wins" in items[2]


def test_default_end_point_covers_finish_cleanup_and_update_but_not_install():
    end = rule_items()[3]
    default = end[end.index("`머지까지`") : end.index("`커밋까지`")]
    for step in ("merge", "finish the Task", "local and remote branch", "worktree", "local main checkout"):
        assert step in default
    assert "only when the user names it (`설치까지`)" in end
    assert "install" not in default.lower()
    assert "running an installer is not" in end


def test_rule_bounds_the_review_rounds_after_a_switch_in_the_middle():
    review = rule_items()[6]
    assert "never lower it" in review
    assert "`auto-run-grant`" in review and "the user's exact words" in review
    assert "finishes as it was begun" in review
    assert "counting the rounds already used" in review
    assert "at most three rounds in total" in review
    assert "Never promote it to an automatic run" in review
    assert "splitting the change is a stop" in review


def test_rule_defines_a_severe_finding_and_allows_one_fix_commit():
    pr = rule_items()[7]
    assert "CRITICAL or HIGH, P0 or P1, or must-fix" in pr
    assert "one commit" in pr and "replaces the fix-round caps" in pr
    assert "did not cause" in pr and "once" in pr[pr.index("did not cause") :]


def test_earlier_message_counts_where_another_rule_wants_a_new_approval():
    approves = rule_items()[5]
    assert "even though it came earlier" in approves
    assert "Every other condition of that rule stays" in approves
    start = rule_items()[4]
    assert "whenever the checkpoint is rewritten" in start
    assert "review rounds and the PR fix commit already used" in start
    assert "mark that line as ended" in start


def test_saved_line_counts_only_in_the_session_that_wrote_it():
    start = rule_items()[4]
    assert "`CLAUDE_CODE_SESSION_ID`" in start and "`CODEX_THREAD_ID`" in start
    assert "only while that ID equals the current session's" in start
    assert "except the line of item 4" in rule_items()[1]


def test_waiting_question_is_settled_only_for_steps_the_mode_approves():
    start = rule_items()[4]
    assert "a step that items 5 to 7 cover" in start
    assert "A question about anything in item 8 still needs its own answer" in start


def test_merge_needs_every_requested_review_of_the_merged_head():
    pr = rule_items()[7]
    assert "every requested review of the head to be merged has finished" in pr[pr.index("Merge only when") :]
    assert "Temporary Task" in rule_items()[5]


@pytest.mark.parametrize(
    "condition",
    [
        "the agreed method, scope or acceptance criteria must change",
        "INCONCLUSIVE",
        "third round",
        "severe review finding or a CI failure remains",
        "install or deployment the user did not name",
        "a new issue",
        "dependency, permission, secret",
        "`pr-override-grant`",
        "takeover",
        "work that is not merged",
        "another session",
        "a check that another rule requires fails",
        "abandoning a Tribunal round",
        "only the user may exclude",
        "a requested review of the head to be merged fails or does not arrive",
        "flashing an image or writing an eFuse",
        "any other change there that the user's request does not name exactly",
    ],
)
def test_rule_names_each_condition_that_stops_it(condition):
    assert condition in rule_items()[8]


def test_both_runtimes_receive_the_pointer_and_the_exception(core, installer):
    guidance = (REPO / "claude-md/global-guidance.md").read_text(encoding="utf-8")
    boundary = next(line for line in guidance.splitlines() if "**승인 경계**" in line)
    assert "앞 단계 승인은 다음 단계를 승인하지 않는다" in boundary
    assert "예외는 사용자가 현재 작업을 승인 없이 진행하라고 명시한 경우뿐" in boundary
    assert RULE in boundary
    section = guidance[guidance.index("## Unattended run on request") :]
    section = section[: section.index("\n---")]
    assert RULE in section and "at any later step" in section
    for index in (1, 3):
        start = guidance.index(f"<!-- claude-config:codex-core-{index}:START -->")
        end = guidance.index(f"<!-- claude-config:codex-core-{index}:END -->")
        assert RULE in guidance[start:end]
    registered = core.RegistrationResult(core.RegistrationStatus.REGISTERED, "jhw7500/claude-config")
    for text in (installer.agents_policy_block(), core.render_nudge_message(registered)):
        assert RULE in text[text.index("앞 단계 승인은 다음 단계를 승인하지 않는다") :]


def test_skill_treats_the_message_as_the_request_it_asks_for():
    skill = read(SKILL / "SKILL.md")
    section = skill[skill.index("## Unattended run") : skill.index("## Progress and cancellation boundary")]
    assert RULE in section
    assert "is the new explicit user request and approval" in section
    assert "the stop after a PASS in step 8" in section
    assert "this section decides" in section and "a user stop or cancel still wins" in section
    assert "items 5 to 8" in section
    assert "It never covers" in section
    for grant in ("`intensity-grant`", "`pr-override-grant`", "abandoning a round", "successor"):
        assert grant in section[section.index("It never covers") :]
    default = skill[skill.index("Default mode:") : skill.index("## Explicit automatic run")]
    assert "an unattended run is that request" in default
    auto = read(SKILL / "references/auto-run.md")
    assert "unattended run" in auto[: auto.index("## Record once before the first round")]
    assert "not this grant, approves PR creation and merge" in auto
    units = read(REPO / "claude-md/guidance/tribunal-review-units.md")
    boundary = units[units.index("연속 실행 지시는 이 중단 경계를 넘지 않는다.") :]
    assert boundary[:200].count("unattended-run.md") == 1


@pytest.mark.parametrize(
    "prompt",
    [
        "승인 없이 알아서 머지까지 해",
        "이제 승인없이 머지까지 진행해",
        "승인요청 없이 끝까지 해줘",
        "묻지 말고 머지까지 해줘",
        "물어보지  말고 정리까지 해",
        "알아서 머지까지",
        "알아서 PR까지 해",
        "승인 없이 진행해",
        "승인 없이 알아서 머지까지 마무리해줘",
        "알아서 머지까지 마무리해",
        "묻지 말고 끝까지 마무리해",
        "승인 없이 머지 마치고 정리까지 해",
        "묻지 않고 머지까지 해",
        "승인 없이 머지까지 않고 싶은 건 빼고 해",
        "승인 없이 머지까지 진행해. 설치는 하지 마",
        "승인 없이 머지까지 진행하되 설치는 하지 마",
        "멈추지 말고 승인 없이 알아서 머지까지 해",
        "걱정하지 말고 승인 없이 머지까지 진행해",
        "중간에 멈추지 말고 알아서 머지까지 해",
        "승인 없이 머지까지 진행하고 안 되면 알려줘",
        "승인 없이 머지까지 진행하고 설치는 하지 마",
        "승인 없이 머지까지 진행해 설치는 하지 마",
        "승인 없이 머지는 하지 말고 PR까지만 진행해",
        "승인 없이 끝까지 진행하고 설치는 하지 마",
        "승인 없이 끝까지 해 안 되는 건 나중에 알려줘",
        "묻지 말고 머지까지 해 중간에 멈춰 서지 말고",
    ],
)
def test_continuation_hook_points_to_the_rule(prompt):
    output = continuation(prompt)
    assert "[UNATTENDED-RUN]" in output and RULE in output
    assert "승인을 만들지 않는다" in output
    assert "거절" in output and "질문" in output and "시작하지 않는다" in output
    assert "[CONTINUOUS-EXEC]" not in output


@pytest.mark.parametrize(
    "prompt",
    [
        "승인 없이 진행하지 말고 물어봐",
        "알아서 머지까지 하지는 마",
        "묻지 말고 머지까지 하지는 말아줘",
        "승인 없이 진행하면 안 됩니다",
        "승인 없이 머지까지 진행하면 안 된다",
        "승인 없이 머지까지 진행하면 안됨",
        "승인 없이 진행하지 않도록 해",
        "승인 없이 머지까지 하지 않도록 해",
        "승인 없이 진행하는 모드는 꺼줘",
        "승인 없이 끝까지 하지 마",
    ],
)
def test_continuation_hook_leaves_a_refusal_to_the_reader(prompt):
    output = continuation(prompt)
    assert "[CONTINUOUS-EXEC]" not in output
    assert "요청인지 거절인지는 사용자의 말을 직접 읽고 판단한다" in output
    assert "거절, 끄거나 멈추라는 말, 질문, 설명이면 시작하지 않는다" in output


@pytest.mark.parametrize("prompt", ["승인 없이 머지하지 마", "승인 없이 머지하면 안 돼", "알아서 해", "진행", "권장으로"])
def test_continuation_hook_ignores_ordinary_answers(prompt):
    assert continuation(prompt) == ""


def test_ordinary_keep_going_keeps_the_one_round_boundary():
    output = continuation("심사 끝까지 계속해")
    assert "[CONTINUOUS-EXEC]" in output and "[UNATTENDED-RUN]" not in output
    assert "한 요청당 한 결정 라운드" in output


@pytest.mark.parametrize("prompt", ["$pre-pr-tribunal 실행해줘", "심사해줘"])
@pytest.mark.parametrize("runtime", ["claude", "codex"])
def test_review_reminder_names_the_only_exception(runtime, prompt):
    message = run_hook(prompt, str(REVIEW_HOOK), runtime)
    assert "이전 '끝까지' 지시는 재심사 승인이 아니다" in message
    assert RULE in message[message.index("이전 '끝까지' 지시는") :]
