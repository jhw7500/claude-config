"""The page that stays in a session, and the files that it sends the reader to (#399)."""
from pathlib import Path
import re
import subprocess

import pytest

from pre_pr_tribunal import cli
from pre_pr_tribunal.model import TribunalError


ROOT = Path(__file__).resolve().parents[2] / "skills" / "pre-pr-tribunal"
REFERENCES = sorted(path.name for path in (ROOT / "references").glob("*.md"))


def text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def flat(name: str) -> str:
    return " ".join(text(name).split())


def reading_rows() -> dict[str, set[str]]:
    """What the reading table names for each moment."""
    table = text("SKILL.md").split("| What you are about to do | Read |\n| --- | --- |\n", 1)[1]
    rows = [line for line in table.split("\n\n", 1)[0].splitlines()]
    cells = [[cell.strip() for cell in row.strip("|").split("|")] for row in rows]
    return {moment: set(re.findall(r"references/([\w-]+\.md)", files)) for moment, files in cells}


def test_the_page_that_stays_in_a_session_is_short():
    # Claude Code puts at most 60,000 characters of an opened skill back after every compaction.
    assert len(text("SKILL.md")) <= 20_000


def test_every_file_that_a_document_names_exists_and_every_file_is_named():
    named = set()
    for name in ("SKILL.md", *(f"references/{reference}" for reference in REFERENCES)):
        body = text(name)
        found = set(re.findall(r"(?<![\w/])references/([\w-]+\.md)", body))
        assert found <= set(REFERENCES), (name, found - set(REFERENCES))
        for target in re.findall(r"\]\(([^)#\s]+\.md)(?:#[\w-]+)?\)", body):
            assert ((ROOT / name).parent / target).is_file(), (name, target)
        named |= found
    assert named == set(REFERENCES)


def test_the_reading_table_sends_each_moment_to_all_of_its_files():
    rows = reading_rows()
    expected = {
        "Start, continue, stop or repeat a review": {"round.md"},
        "Resume or abandon a round": {"recovery.md", "round.md", "evidence-reuse.md", "auto-run.md"},
        "Reuse captured evidence": {"evidence-reuse.md", "round.md"},
        "Run or stop the automatic mode": {"auto-run.md", "round.md"},
        "Create a PR for a branch in another worktree": {"pr-gate.md", "round.md"},
    }
    assert len(rows) == len(expected)
    for start, files in expected.items():
        moments = [moment for moment in rows if moment.startswith(start)]
        assert len(moments) == 1, start
        assert rows[moments[0]] == files, start
    # An unattended run in `iterative` mode records the same grant, so it needs the same file.
    automatic = next(moment for moment in rows if moment.startswith("Run or stop the automatic mode"))
    assert "100 자동" in automatic and "an unattended run" in automatic and "`auto-run-grant`" in automatic
    skill = flat("SKILL.md")
    assert "read its files completely before the first action it names" in skill
    assert "after a compaction read the files of your row again before you go on, even in the middle of a step" in skill
    # Each file says the same at its own start, because a reader can reach it another way.
    assert "Read this file completely before the first command of a review, and again after a compaction." in text(
        "references/round.md"
    )
    for name in ("references/recovery.md", "references/evidence-reuse.md"):
        assert "Read this file together with `references/round.md`" in text(name)


@pytest.mark.parametrize(
    "rule",
    (
        "Do not move the installed runtime or skill while a round is pending in any repository on either runtime.",
        "Updating a checkout that the installed skill or runtime links to, such as fast-forwarding it after a merge",
        "look for an `in_progress` verdict in every `.review` under the home directory, at any depth",
        "do not run `git fetch origin` or a script that runs it, such as merge-then-sync",
        # An active automatic grant covers its own transitions, so the rule names the default mode.
        "in default mode, any terminal verdict in this worktree's `.review`, even a `skipped` one or one from another "
        "branch, needs a fresh grant that the user approved for exactly that transition",
        # A revocation after `re-review-preview` voids the approval of that preview.
        "Before a round-1 `begin`, and before its `re-review-preview` when a terminal verdict exists, revoke any stored "
        "`intensity-grant` unless the user approved a lowering for this round, and tell the user when that removed one",
        "never choose or infer the user's approval",
        # A fix of an open PR has no PASS of its own.
        "Before the branch has a PR, push only after a PASS and with the user's approval of the push.",
        "never delete or reset `.review` on your own",
        "If `.review/auto-runs.json` exists, do not move the directory either",
        "unknown liveness of a reviewer is an integrity stop",
        # The merge comes after the round, when the text of the round file may be gone.
        "when only Reviewer B ran (the bound policy's reasons contain `single-mode-reviewer-b-only`), request both the "
        "Claude and the Codex review on that PR, and if either is missing on the head to be merged, tell the user which "
        "one before the merge.",
        "One user request authorizes at most one decision round",
        "After any finalized FAIL or INCONCLUSIVE, report and stop.",
        "A user stop/cancel request halts new dispatch, fixes, tests, and round starts.",
        "under the capacity contract (`references/native-capacity.md`)",
        "Do not send any peer report or peer decision to another reviewer.",
        "Stop before `finalize` for an uncertain reviewer process",
    ),
)
def test_rules_for_every_moment_stay_on_the_page(rule):
    assert rule in flat("SKILL.md")


def test_step_numbers_outside_the_round_file_say_which_file_they_mean():
    steps = {int(number) for number in re.findall(r"(?m)^(\d+)\. ", text("references/round.md"))}
    assert steps == set(range(1, 11))
    assert "A step number on this page means that step of `references/round.md`." in flat("SKILL.md")
    for name in ("references/recovery.md", "references/evidence-reuse.md"):
        assert "a step number here means a step of that file" in flat(name)
    for name in ("SKILL.md", "references/round.md", "references/recovery.md", "references/evidence-reuse.md"):
        used = {int(number) for number in re.findall(r"\bsteps? (\d+)", text(name))}
        assert used <= steps, (name, used - steps)
    # This file numbers steps of its own: a bare number means one of those, and these two are all it needs.
    capacity = text("references/native-capacity.md")
    assert re.findall(r"\bstep (\d+)(?! in `references/round\.md`)", capacity) == ["2", "4"]
    assert re.findall(r"\bstep (\d+) in `references/round\.md`", capacity) == ["6"]
    # Rules that left the page are no longer "the skill's".
    assert "the skill's" not in capacity


def helper_value(argument: str) -> str:
    """The value that bash hands to the helper for a documented `--command` argument."""
    return subprocess.run(
        ["/bin/bash", "-c", f'set -- {argument}; printf %s "$2"'], check=True, capture_output=True, text=True,
    ).stdout


def test_reviewer_b_example_for_a_multi_line_program_passes_the_helper():
    examples = re.findall(r"`(--command 'python3 -c .*?)`[:.]", text("references/reviewer-b.md"))
    assert len(examples) == 1, examples
    value = helper_value(examples[0])
    assert "\n" not in value
    assert cli.report_command(value) == value
    ran = subprocess.run(["/bin/bash", "-c", value], check=True, capture_output=True, text=True)
    assert ran.stdout == "['-c']\n"
    # The form that reviewers wrote instead: the outer quoting turns `\n` into a line break first.
    wrapped = helper_value("--command $'python3 -c \\'import sys\\nprint(sys.argv)\\''")
    assert "\n" in wrapped
    with pytest.raises(TribunalError):
        cli.report_command(wrapped)
