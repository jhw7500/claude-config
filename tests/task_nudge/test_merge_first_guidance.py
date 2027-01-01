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


def test_severe_results_still_stop_before_the_merge():
    text = section()
    assert "Stop and ask when the review does not pass" in text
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
