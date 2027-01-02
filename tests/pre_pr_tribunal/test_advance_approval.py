"""An answer from before the review may cover what only outside equipment can settle, and nothing else (#411)."""
from dataclasses import fields
from pathlib import Path

import pytest

from pre_pr_tribunal.model import UNVERIFIED_REASON_PREFIXES, GateStatus
from pre_pr_tribunal.policy import MAX_REASON_BYTES
from pre_pr_tribunal.verdict_store import Verdict


REPO = Path(__file__).resolve().parents[2]
ROUND = "skills/pre-pr-tribunal/references/round.md"
SKILL = "skills/pre-pr-tribunal/SKILL.md"
GUIDANCE = "claude-md/global-guidance.md"
HEADING = "### Approval in advance for evidence from outside equipment"
NEXT = "### Terminal non-pass user override"


def flat(name: str) -> str:
    return " ".join((REPO / name).read_text(encoding="utf-8").split())


def section() -> str:
    text = flat(ROUND)
    assert text.count(HEADING + " ") == 1
    return text.split(HEADING, 1)[1].split(NEXT, 1)[0]


def test_only_outside_equipment_can_be_approved_in_advance():
    text = section()
    for equipment in ("a board or a test bench", "a hosted CI run", "a Windows PC", "an outside account"):
        assert equipment in text
    # A release gate that had failed in the view was once reported as unavailable, so these never qualify.
    assert (
        "An item that a repository test, a submodule, a build output, root rights or more time could settle is never one of these"
        in text
    )


def test_the_question_says_what_the_answer_covers():
    text = section()
    assert "The question also said that Reviewer B cannot check the item, that the round then ends INCONCLUSIVE" in text
    assert "to the PR, or to the merge too" in text
    # A commit message with a measurement is written after the first question.
    assert "For an item that appears later, such as a board measurement in a commit message, ask once before `begin`." in text


def test_the_list_is_word_for_word_and_fixed_before_the_round():
    text = section()
    assert (
        "the answer counts only for an item that the question quoted as one line, copied word for word from a completion condition of the issue or from a commit message"
        in text
    )
    assert "it holds the quoted lines that the user approved. `begin` fixes it: add and reword nothing after it." in text


def test_the_answer_is_written_down_and_stays_with_its_session():
    # The answer comes before the work and the review, so a compaction can drop it from the conversation.
    text = section()
    assert "As soon as the user answers, write it to the `HANDOFF.<session>.md` checkpoint" in text
    for part in ("the equipment", "how far the work goes on", "the user's exact answer", "the ID of this session (`CLAUDE_CODE_SESSION_ID` or `CODEX_THREAD_ID`)"):
        assert part in text.split("As soon as the user answers", 1)[1].split("keep it there", 1)[0]
    assert "After the round, compare with that record, not with your memory." in text
    assert "another session, also one that resumes the round, has no approval in advance" in text


def test_the_answer_covers_one_round_and_one_grant():
    text = section()
    assert "the answer covers only the first `begin` after it" in text
    assert "A later `begin`, such as the one after a FAIL and its fix, needs a new answer." in text
    assert "a commit after the answer changes what it measured" in text
    assert "the earlier answer is the user's answer there, for one grant" in text
    assert "When the PR command fails after it used that grant, ask before you record another." in text
    # The gate uses up the grant before the command runs, so a failed command leaves none.
    assert "a failed command requires a new explicit user approval and a new grant" in flat(ROUND)


def test_the_record_is_marked_before_the_answer_is_spent():
    # A compaction keeps the session ID, and the gate deletes a used grant, so only the record can show a spent answer.
    text = section()
    assert "right after `begin`, the `created_at` of `.review/verdict.json`" in text
    assert "right before you record the grant, the word `used`" in text
    assert "The record approves only the round whose `created_at` it names, and nothing once it says `used`." in text
    assert "created_at" in {field.name for field in fields(Verdict)}


def test_the_recorded_reason_fits_what_the_runtime_accepts():
    assert f"`--reason` takes one line of at most {MAX_REASON_BYTES:,} bytes" in section()
    assert "leave the items to the PR body" in section()


def test_every_condition_must_hold_and_any_other_result_stops():
    text = section()
    conditions, stops = text.split("go on without another question only when all of these hold:", 1)[1].split("Otherwise stop, report and ask as the next section says.", 1)
    assert "`gate_status` is `inconclusive` and no CRITICAL or HIGH finding is open" in conditions
    assert "every `unverified` claim of Reviewer B is about one item on the list, and about nothing more" in conditions
    assert "every reason starts with `UNAVAILABLE:` and gives only the absence of the equipment that the user approved" in conditions
    for stop in (
        "a claim that is not on the list although it needs the same equipment",
        "a reason that also reports a run that failed or timed out",
        "a reason with another prefix",
        "other equipment",
        "any doubt about whether a claim matches",
    ):
        assert stop in stops


def test_the_conditions_name_values_that_the_runtime_writes():
    assert GateStatus.INCONCLUSIVE.value == "inconclusive"
    assert "UNAVAILABLE:" in UNVERIFIED_REASON_PREFIXES
    # The other reasons stop, so the section must not accept one of them by name.
    for prefix in set(UNVERIFIED_REASON_PREFIXES) - {"UNAVAILABLE:"}:
        assert prefix not in section()


def test_what_was_not_checked_stays_visible():
    text = section()
    assert "the verdict stays INCONCLUSIVE, so never call it a pass" in text
    assert "Write every unverified item with its reason into the PR body" in text
    assert "repeat them in your final report" in text
    assert "When nobody has measured a completion condition yet, write `Refs` instead of a closing keyword." in text


def test_runs_without_questions_keep_their_own_stops():
    assert "An unattended run, an automatic run and a round-3 FAIL never use this section" in section()
    assert "the Tribunal ends INCONCLUSIVE" in flat("claude-md/guidance/unattended-run.md")
    assert "Stop on INCONCLUSIVE" in flat("skills/pre-pr-tribunal/references/auto-run.md")
    assert "It never covers an `intensity-grant` that lowers the floor, a `pr-override-grant`" in flat(SKILL)


@pytest.mark.parametrize(
    "name, stop, exception",
    (
        (SKILL, "After any finalized FAIL or INCONCLUSIVE, report and stop.", 'covers under "Approval in advance for evidence from outside equipment"'),
        (SKILL, "push only after a PASS and with the user's approval of the push.", "every condition of the approval in advance in `references/round.md` is the approval of the push, of one override and of the PR for that verdict"),
        (ROUND, "Push only in step 8: after a PASS, with the user's approval of the push", "or under the approval in advance described below"),
        (ROUND, "If it is INCONCLUSIVE, compare it with the approval in advance described below", "unless every condition there holds, report the missing evidence and stop non-pass"),
        (ROUND, "Show the user the returned exact bound head SHA", "covers this verdict and its record does not say `used`, that earlier answer is the user's answer: show these values as information and do not ask again"),
        (GUIDANCE, "Stop and ask when a review does not pass, fails or does not arrive", "unless the answer about the equipment above covers that result"),
        (GUIDANCE, "After FAIL or INCONCLUSIVE, report the result and stop", "the skill's approval in advance for outside equipment"),
        ("claude-md/guidance/tribunal-review-units.md", "기본 모드에서는 FAIL/INCONCLUSIVE 뒤 결과를 보고 멈춘다.", "`references/round.md`의 사전 승인 조건이 모두 맞으면"),
        ("hooks/README.md", "FAIL/INCONCLUSIVE 뒤 즉시 중단이 기본이다.", "저장소 밖 장비가 있어야 확인되는 항목을 심사 전에 승인받은 INCONCLUSIVE만 예외"),
        ("hooks/README.md", "명시적 답을 받은 뒤에만 다음 relayed grant를 기록한다.", "심사 전에 장비 항목을 승인받은 INCONCLUSIVE에서는"),
        ("README.md", "verdict/runtime에 결합된 one-shot grant를 기록할 수 있다.", "심사 전에 장비 항목을 승인받은 INCONCLUSIVE에서는"),
        ("hooks/README.md", "finalize된 INCONCLUSIVE verdict다. 이번 요청에서는 멈춘다.", "심사 전에 장비 항목을 승인받았고 스킬의 조건이 모두 맞으면 그 답이 이 결정이다"),
    ),
)
def test_every_stop_after_such_a_round_names_the_exception(name, stop, exception):
    """A stop without the exception beside it would send the reader back to a second question."""
    text = flat(name)
    assert text.count(stop) == 1
    after = text.split(stop, 1)[1]
    assert exception in after[:600]


def test_the_first_question_names_the_equipment():
    text = flat(GUIDANCE).split("## Offer the merge in the first question", 1)[1].split(" --- ", 1)[0]
    assert "quote the item word for word in the question, name the equipment, say that the review will then end INCONCLUSIVE" in text
    assert "make going on in that case part of the first option" in text
    assert "The skill's `references/round.md` says which results this answer covers." in text
    step = flat(ROUND).split(" 3. Before `begin`", 1)[1].split(" 4. Generate one projection", 1)[0]
    assert "before `begin`, with a question that quotes the item." in step
