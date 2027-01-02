"""The first question about how far to go offers the merge, and says what stops the work before it."""

from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
HEADING = "## Offer the merge in the first question — 첫 질문에 병합까지 내놓기 (전역)"


def section() -> str:
    guidance = (REPO / "claude-md/global-guidance.md").read_text(encoding="utf-8")
    assert guidance.count(HEADING) == 1
    text = guidance[guidance.index(HEADING) :]
    return " ".join(text[: text.index("\n---")].split())


def test_first_question_offers_the_merge_before_a_stop():
    text = section()
    assert "When you ask whether or how far to go with a change that reaches its default branch through a PR" in text
    assert "make `병합까지 (권장)` the first option and a stop before the merge the second" in text
    assert "Do not wait for the user to ask for it, and do not announce a separate question about the merge." in text


def test_question_names_what_the_answer_approves():
    text = section()
    assert "In the question, name the steps that the first option covers" in text
    for step in ("the Task start if there is one", "one review round", "push, PR, merge, Task finish, cleanup"):
        assert step in text
    assert "and say when you will stop and ask" in text
    assert "The answer approves the steps it names. Do them without another question" in text


def test_a_named_task_start_meets_rule_nine_and_registrations_do_not():
    # Working rule 9 asks for an explicit approval of each: the issue, the registration and the Task start.
    text = section()
    assert "A Task start named there has the explicit approval that working rule 9 requires" in text
    assert "a new issue and a Project registration still need their own" in text


def test_merge_waits_for_every_review_and_ci_run():
    text = section()
    assert "Merge only after every requested review and every CI run of the head to be merged has finished." in text
    # The rule for findings after a Tribunal PASS fixes them at once; this option keeps it.
    assert "Handle lower findings as after any PASS, without a question: fix those worth fixing in one commit" in text
    assert "Report the findings after the merge." in text


def test_a_fix_commit_is_reviewed_before_the_merge():
    # Without this, a new head has no requested review left to wait for and the fix merges unread.
    assert "then request the reviews again on the new head" in section()


def test_the_answer_covers_the_stop_after_a_tribunal_pass():
    text = section()
    rule = "Where `pre-pr-tribunal` tells you to stop after a PASS or asks for an approval of the push or the PR, this answer is that approval"
    assert rule in text
    # The stops this refers to must still be in the skill, or the sentence points at nothing.
    skill = REPO / "skills/pre-pr-tribunal"
    assert "push only after a PASS and with the user's approval of the push" in (skill / "SKILL.md").read_text(encoding="utf-8")
    step = (skill / "references/round.md").read_text(encoding="utf-8")
    assert "If `finalize` passes, report the bound HEAD and diff SHA-256, prepare the PR body as follows, and stop." in step


def test_severe_results_still_stop_before_the_merge():
    text = section()
    assert "Stop and ask when a review does not pass, fails or does not arrive" in text
    assert "a severe finding (CRITICAL or HIGH, P0 or P1, must-fix) or a CI failure" in text
    assert "or when the scope has to change" in text
    # An unattended run may review again by itself, this option may not.
    assert "This is not an unattended run." in text


def test_install_deploy_and_device_changes_are_asked_separately():
    assert (
        "Installing, deploying and changing a board or the user's PC are not part of this option: ask about them separately."
        in section()
    )


def test_a_check_by_the_user_puts_the_stop_first():
    text = section()
    assert "Put the stop before the merge first only when the user has to look at or try something before the merge" in text
    assert "name that thing in the question" in text
