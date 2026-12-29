"""Issues #312, #365 and #391: the gate judges only a command whose text names a PR creation.

``test_command_without_*`` and ``test_code_the_text_does_not_show_*`` fail on
code that judges every command. ``test_command_that_names_*`` is a preservation
check that passes before and after; each case needs one part of the rule.
"""

from pathlib import Path

import pytest

from pre_pr_tribunal.gate import GateCode, evaluate_gate
from pre_pr_tribunal.shell_scan import ScanKind, scan_pr_create
from tests.pre_pr_tribunal.test_shell_scan import _TASK_TEMPORARY_START_BLOCK


@pytest.mark.parametrize(
    "command",
    (
        "for f in a b; do a=$(sha256sum $f | cut -c1-16); echo $a; done",
        'for n in a.py b.py; do s=$(git ls-files | grep -E "(^|/)$n$" | head -1); echo "$s"; done',
        'L=/tmp/x.sh; bash -n "$L"',
        "docker inspect $(docker ps -aq)",
        "T=/x/tool.sh; R=abc; $T run --id $R",
        "B=/x/build; find $B/conf -name '*.c'",
        "cp {a,b} /x",
        # `gh` inside another word names no program (#365).
        'for f in a b; do bash "$f" preflight; done',
        "for s in a b; do npx playwright test $s; done",
        "for n in a b; do echo $n right; done",
        'L=/x/a.sh; bash -n "$L" through',
        "for t in $GH_TOKEN; do echo $t; done",
        "grep -c high $(ls)",
        # `pr` and `new` in one command, but not as a PR creation (#391).
        'for f in a b; do bash "$f" pr-body.md new; done',
        "for n in 1 2; do echo $n PR and new head; done",
        "for f in $(ls); do pr=$f; echo new $pr; done",
        "for s in a b; do echo $s expr create; done",
        "for s in a b; do echo $s PR newer; done",
        pytest.param(_TASK_TEMPORARY_START_BLOCK, id="task-temporary-start-block"),
    ),
)
def test_command_without_a_pr_creation_name_passes(tmp_path: Path, command: str):
    # The scanner alone still refuses it, so only the scope rule lets it pass.
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE

    decision = evaluate_gate(tmp_path, command)

    assert (decision.block, decision.code) == (False, GateCode.NOT_PR_CREATE)


# The gate prevents mistakes, so these are accepted limits, not cases to fix:
# the code to run is not in the command, or its name is hidden on purpose.
@pytest.mark.parametrize(
    "command",
    (
        "bash < /tmp/run.sh",
        'eval "$(cat /tmp/command.txt)"',
        "source <(sed -n '1,9p' /x/pr.md)",
        'S=/tmp/run.sh; bash "$S"',
        '"$g" pr "$x"',
        "g$'\\x68' p$'\\x72' c$'\\x72'eate --base master",
        "$a$b {pr,create} --base master",
    ),
)
def test_code_the_text_does_not_show_is_out_of_scope(tmp_path: Path, command: str):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE

    decision = evaluate_gate(tmp_path, command)

    assert (decision.block, decision.code) == (False, GateCode.NOT_PR_CREATE)


@pytest.mark.parametrize(
    "command",
    (
        pytest.param("gh pr x* new", id="gh"),
        pytest.param('g""h "$x" "$y"', id="gh-quoted"),
        pytest.param('. /x/env.sh; "$GH" "${ARGS[@]}"', id="gh-upper-case"),
        pytest.param('g\\\nh "$x" "$y"', id="gh-two-lines"),
        pytest.param('/usr/bin/gh pr "$x"', id="gh-path"),
        pytest.param('${a}gh pr "$x"', id="gh-after-variable"),
        pytest.param('$1gh pr "$x"', id="gh-after-positional"),
        pytest.param('env -S"gh pr $x"', id="gh-after-option-quote"),
        pytest.param("bash -c $'cd /x\\ngh pr '\"$x\"", id="gh-after-escape"),
        pytest.param("bash -c $'cd /x\\x0agh pr '\"$x\"", id="gh-after-hex-escape"),
        pytest.param("printf 'gh\\tpr\\tcreate' | bash", id="gh-before-escape"),
        pytest.param('env -iSgh pr "$x"', id="gh-after-option-letters"),
        pytest.param("$a$b pr create --base master", id="pr-create"),
        pytest.param("$a$b pr new --base master", id="pr-new"),
        pytest.param("$a$b pr --base master create", id="pr-option-create"),
        pytest.param(f"$a$b pr --title {'x' * 180} create", id="pr-far-create"),
        pytest.param("$a$b pr --title 'a b c' create", id="pr-option-words-create"),
        pytest.param('$a$b pr "$o" create', id="pr-variable-create"),
        pytest.param("$a$b pr 2>&1 create", id="pr-redirection-create"),
        # Bash drops or expands what stands between, so each still runs `pr create`.
        pytest.param("$a$b pr &>/x/log create", id="pr-both-streams-create"),
        pytest.param("$a$b pr {fd}>/x/log create", id="pr-named-descriptor-create"),
        pytest.param("$a$b pr>/x/log create", id="pr-attached-redirection-create"),
        pytest.param("$a$b pr&>>/x/log create", id="pr-attached-both-streams-create"),
        pytest.param("$a$b pr `:` create", id="pr-backtick-create"),
        pytest.param("$a$b pr $'create' --base master", id="pr-ansi-c-create"),
        pytest.param("$a$b pr ${u:-create} --base master", id="pr-default-value-create"),
        pytest.param("$a$b pr${IFS}create --base master", id="pr-attached-variable-create"),
        pytest.param("$a$b p\"r\" cre'a'te", id="pr-create-quoted"),
        pytest.param("$a$b \\pr cr\\eate", id="pr-create-escaped"),
        pytest.param("$a$b pr \\\n  create --base master", id="pr-create-two-lines"),
        pytest.param('A=("$a" pr\n  create); "${A[@]}"', id="pr-create-array-lines"),
    ),
)
def test_command_that_names_a_pr_creation_is_still_refused(
    tmp_path: Path, command: str
):
    decision = evaluate_gate(tmp_path, command)

    assert (decision.block, decision.code) == (True, GateCode.COMMAND_AMBIGUOUS)


def test_words_joined_over_line_continuations_are_still_judged(tmp_path: Path):
    # Bash drops each backslash-newline pair, so this runs `gh pr create`.
    command = "g\\\nh p\\\nr cre\\\nate --base master"
    assert scan_pr_create(command).kind is ScanKind.PR_CREATE

    assert evaluate_gate(tmp_path, command).block
