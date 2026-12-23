from pathlib import Path
import hashlib
import subprocess
import time

import pytest

from pre_pr_tribunal import gate, shell_scan
from pre_pr_tribunal.gate import GateCode, evaluate_gate
from pre_pr_tribunal.shell_scan import (
    MAX_COMMAND_BYTES,
    MAX_RECURSION,
    MAX_TOKENS,
    ScanKind,
    ScanResult,
    scan_pr_create,
)


@pytest.fixture(autouse=True)
def _every_command_reaches_the_scanner(monkeypatch):
    """Judge every command here; test_gate_scope.py covers which ones are judged."""
    monkeypatch.setattr(gate, "_names_pr_creation", lambda command: True)


@pytest.mark.parametrize(
    "command",
    [
        "gh pr create",
        "/usr/bin/gh pr create --base master",
        "./tools/gh pr create",
        "FOO=1 command gh pr create",
        "FOO='two words' gh pr create",
        "command -- gh pr create",
        "env FOO=1 gh --repo owner/repo pr create",
        "bash -c 'gh pr create --draft'",
        "bash -ec 'gh pr create --draft'",
        'dash -c "gh pr create --draft"',
        "/bin/sh -c 'gh pr create' shell-name",
        "g\\\nh pr create",
        "gh pr \\\ncreate",
    ],
)
def test_detects_executable_pr_create(command):
    assert scan_pr_create(command).kind is ScanKind.PR_CREATE


@pytest.mark.parametrize(
    "command",
    [
        "cd ../other && gh pr create --base master",
        "git commit -am stale && gh pr create --base master",
        "gh pr create --base master >result.txt",
        'gh pr create --base master --title "$(git rev-parse HEAD)"',
        "env -C ../other gh pr create --base master",
        "time -o timing.txt gh pr create --base master",
        "env -i -u OLD -C /tmp FOO=1 gh pr create",
        "env --ignore-environment --unset=OLD --chdir=/tmp gh pr create",
        "tests && gh pr create",
        "tests || gh pr create",
        "tests; gh pr create",
        "tests | gh pr create",
        "tests & gh pr create",
        "tests\ngh pr create",
        "(gh pr create)",
        "echo $(gh pr create)",
        'echo "$(gh pr create)"',
        "FOO=$(gh pr create) true",
        "echo $(printf x; command -- gh pr create)",
        "echo `gh pr create`",
        'echo "`gh pr create`"',
        "echo >$(gh pr create) output",
        "<input gh pr create",
        "2>/tmp/pr-create.log gh pr create",
    ],
)
def test_unsafe_context_cannot_run_before_bound_pr_create(command):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE


@pytest.mark.parametrize(
    "command",
    [
        "exec -- gh pr create --draft",
        "exec -ll gh pr create --draft",
        "exec -cla alias gh pr create --draft",
        "exec -acl gh pr create --draft",
        "exec -a alias -cl gh pr create --draft",
        "{ command -- gh pr create --draft; }",
        "! command -- gh pr create --draft",
        "if ! false; then gh pr create --draft; fi",
        "for item in only; do gh pr create --draft; break; done",
        "time -p gh pr create --draft",
        "/usr/bin/time -f elapsed gh pr create --draft",
        "/usr/bin/time --format=elapsed gh pr create --draft",
    ],
)
def test_shell_control_candidates_are_not_silently_ignored(command):
    assert scan_pr_create(command).kind in {
        ScanKind.PR_CREATE,
        ScanKind.AMBIGUOUS_CANDIDATE,
    }


@pytest.mark.parametrize(
    "command",
    [
        "! PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
        "time PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
        "coproc PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
        "if true; then PATH=/usr/bin:/bin /usr/bin/gh pr create --base master; fi",
        "while false; do PATH=/usr/bin:/bin /usr/bin/gh pr create --base master; done",
        "until true; do PATH=/usr/bin:/bin /usr/bin/gh pr create --base master; done",
    ],
)
def test_path_bound_candidates_after_control_prefix_are_ambiguous(command):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE


@pytest.mark.parametrize(
    "command",
    [
        "nohup /usr/bin/gh pr create --base master",
        "nice -n 1 /usr/bin/gh pr create --base master",
        "stdbuf -oL /usr/bin/gh pr create --base master",
        "setsid --fork /usr/bin/gh pr create --base master",
        "sudo -n PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
    ],
)
def test_known_execution_wrapper_candidates_are_ambiguous(command):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE


@pytest.mark.parametrize(
    "command",
    [
        "eval /usr/bin/gh pr create --base master",
        "eval -- /usr/bin/gh pr create --base master",
        "eval '/usr/bin/gh pr' create --base master",
        'eval "$launcher" pr create --base master',
        'eval "$(printf /usr/bin/gh)" pr create --base master',
        "eval eval /usr/bin/gh pr create --base master",
        "builtin eval 'eval /usr/bin/gh pr' create --base master",
    ],
)
def test_eval_constructed_candidates_are_ambiguous(command):
    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "UNSAFE_PR_CONTEXT"
    )


def test_eval_unrelated_argument_data_is_not_a_candidate():
    assert scan_pr_create("eval printf '%s' \"'gh pr create'\"") == ScanResult(
        ScanKind.NO_MATCH
    )


@pytest.mark.parametrize(
    "wrapper", ["nohup", "nice -n 1", "stdbuf -oL", "setsid --fork", "sudo -n"]
)
def test_known_execution_wrapper_argument_data_remains_unrelated(wrapper):
    # The wrapped command is judged as the command: a shell it runs reads stdin.
    assert scan_pr_create(f"{wrapper} bash") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "SHELL_STDIN_SCRIPT"
    )
    data = f"{wrapper} printf '%s' '/usr/bin/gh pr create --base master'"
    assert scan_pr_create(data).kind is ScanKind.NO_MATCH


@pytest.mark.parametrize(
    "command",
    [
        "timeout 2 /usr/bin/gh pr create --base master",
        "timeout --signal TERM 2 /usr/bin/gh pr create --base master",
        "taskset 0x1 /usr/bin/gh pr create --base master",
        "taskset --cpu-list 0 /usr/bin/gh pr create --base master",
        "chrt --idle 0 /usr/bin/gh pr create --base master",
        "ionice --class 3 /usr/bin/gh pr create --base master",
        "builtin command /usr/bin/gh pr create --base master",
        "builtin exec /usr/bin/gh pr create --base master",
    ],
)
def test_transparent_execution_launcher_candidates_are_ambiguous(command):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


@pytest.mark.parametrize(
    ("launcher", "shell"),
    [
        ("timeout 2", "bash"),
        ("taskset 0x1", "bash"),
        ("chrt --idle 0", "bash"),
        ("ionice --class 3", "bash"),
        ("builtin", "source /dev/stdin"),
    ],
)
def test_transparent_execution_launcher_argument_data_remains_unrelated(
    launcher, shell
):
    assert scan_pr_create(f"{launcher} {shell}") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "SHELL_STDIN_SCRIPT"
    )
    data = f"{launcher} printf '%s' '/usr/bin/gh pr create --base master'"
    assert scan_pr_create(data).kind is ScanKind.NO_MATCH


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("rtk gh pr create --base master", "UNKNOWN_LAUNCHER"),
        ("rtk proxy gh pr create --base master", "UNKNOWN_LAUNCHER"),
        ("rtk /usr/bin/gh pr create --base master", "UNKNOWN_LAUNCHER"),
        ("xargs -0 gh pr create --base master", "UNKNOWN_LAUNCHER"),
        ("npx gh pr create --base master", "UNKNOWN_LAUNCHER"),
        ("unbuffer gh pr create --base master", "UNKNOWN_LAUNCHER"),
        ("nohup rtk gh pr create --base master", "UNKNOWN_LAUNCHER"),
        ('"FOO=1" gh pr create', "UNKNOWN_LAUNCHER"),
        ("bash script.sh gh pr create", "UNKNOWN_LAUNCHER"),
        ("bash -c '\"$@\"' _ gh pr create", "DYNAMIC_PR_ARGUMENT"),
        ("sh -c 'exec \"$@\"' sh gh pr create", "DYNAMIC_PR_ARGUMENT"),
    ],
)
def test_unknown_launcher_candidates_are_ambiguous(command, reason):
    assert scan_pr_create(command) == ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, reason)
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


@pytest.mark.parametrize(
    "command",
    [
        "case x in *) rtk gh pr create --base master ;; esac",
        "f() { :; }; xargs -0 gh pr create --base master",
        "case x in *) bash script.sh gh pr create ;; esac",
        "case x in *) bash -s gh pr create ;; esac",
        "case x in *) bash -c '\"$@\"' _ gh pr create ;; esac",
    ],
)
def test_unknown_launcher_candidates_are_ambiguous_without_a_full_parse(command):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE


def test_unknown_launcher_candidate_beyond_the_size_limit_is_ambiguous():
    command = "rtk gh pr create --base master; echo " + "x" * MAX_COMMAND_BYTES

    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "COMMAND_LIMIT"
    )


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'echo ok' _ pr create",
        "rtk gh pr view 1",
    ],
)
def test_argument_only_commands_with_pr_create_words_remain_unrelated(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH


@pytest.mark.parametrize(
    "command",
    [
        "builtin builtin command /usr/bin/gh pr create --base master",
        "builtin -- builtin -- exec /usr/bin/gh pr create --base master",
    ],
)
def test_nested_builtin_launchers_are_ambiguous(command):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


def test_nested_builtin_argument_data_remains_unrelated():
    command = "builtin -- builtin -- source /dev/stdin"
    data = "builtin -- builtin -- printf '%s' '/usr/bin/gh pr create --base master'"

    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "SHELL_STDIN_SCRIPT"
    )
    assert scan_pr_create(data).kind is ScanKind.NO_MATCH


@pytest.mark.parametrize(
    "command",
    [
        "taskset -ca 0 /usr/bin/gh pr create --base master",
        "taskset -ac 0 /usr/bin/gh pr create --base master",
        "taskset -c -a 0 /usr/bin/gh pr create --base master",
    ],
)
def test_taskset_short_option_clusters_are_ambiguous(command):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


@pytest.mark.parametrize("launcher", ["taskset -ca 0", "taskset -ac 0", "taskset -c -a 0"])
def test_taskset_short_option_cluster_argument_data_remains_unrelated(launcher):
    assert scan_pr_create(f"{launcher} bash") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "SHELL_STDIN_SCRIPT"
    )
    data = f"{launcher} printf '%s' '/usr/bin/gh pr create --base master'"
    assert scan_pr_create(data).kind is ScanKind.NO_MATCH


@pytest.mark.parametrize(
    "command",
    [
        "g$'h' pr create --draft",
        "g$'\\150' pr create --draft",
        "gh p$'r' create --draft",
        "gh pr c$'reate' --draft",
        "gh $'--re\\160o=owner/repo' pr create --draft",
        "e$'\\170'ec -cl gh pr create --draft",
        "exec $'-\\143l' gh pr create --draft",
    ],
)
def test_ansi_c_candidate_words_are_not_silently_ignored(command):
    assert scan_pr_create(command).kind in {
        ScanKind.PR_CREATE,
        ScanKind.AMBIGUOUS_CANDIDATE,
    }


@pytest.mark.parametrize(
    "command",
    [
        "g$'\\x68' p$'\\x72' c$'\\x72'eate --base master",
        "bash -c $'g\\x68 pr create --base master'",
        'bash -c "gh pr create --base master $DYNAMIC"',
        "env -S 'gh pr create --base master'",
        "env --split-string='gh pr create --base master'",
    ],
)
def test_alternate_argv_pr_candidates_are_not_ignored(command):
    assert scan_pr_create(command).kind in {
        ScanKind.PR_CREATE,
        ScanKind.AMBIGUOUS_CANDIDATE,
    }


@pytest.mark.parametrize(
    "command",
    [
        "env -vS 'gh pr create --base master'",
        "env -iS 'gh pr create --base master'",
        "env -ivS 'gh pr create --base master'",
        "env -vS'gh pr create --base master'",
        "env -iv -S 'gh pr create --base master'",
        "env -vuOLD -S 'gh pr create --base master'",
        "env --unset OLD --debug --s='gh pr create --base master'",
        "env --split-string= gh pr create --base master",
        "env -S '' -S 'gh pr create --base master'",
        "env --split-string= --s='gh pr create --base master'",
        "env --s='gh pr create --base master'",
        "env --split-str='gh pr create --base master'",
        "env -S 'gh' pr create --base master",
        "bash -O extglob -c 'gh pr create --base master'",
        "bash -eO extglob -c 'gh pr create --base master'",
        "bash -o posix -c 'gh pr create --base master'",
        "bash -ro posix -c 'gh pr create --base master'",
        "bash +O extglob -c 'gh pr create --base master'",
        "gh pr --repo owner/repository create --base master",
        "gh pr -Rowner/repository create --base master",
    ],
)
def test_round_two_alternate_argv_candidates_are_not_ignored(command):
    assert scan_pr_create(command).kind in {
        ScanKind.PR_CREATE,
        ScanKind.AMBIGUOUS_CANDIDATE,
    }


@pytest.mark.parametrize(
    "command",
    [
        'env -- "gh" pr create --base master',
        r"env -- \g\h pr create --base master",
        'command -p "gh" pr create --base master',
        r"command -p \g\h pr create --base master",
        r"env -S 'gh\cignored' pr create --base master",
        r"env --split-string='gh\cignored' pr create --base master",
        "exec $OPTS gh pr create --base master",
        "time $OPTS gh pr create --base master",
        "command $OPTS gh pr create --base master",
        "gh $OPTS pr create --base master",
    ],
)
def test_round_three_executable_candidates_are_not_ignored(command):
    assert scan_pr_create(command).kind in {
        ScanKind.PR_CREATE,
        ScanKind.AMBIGUOUS_CANDIDATE,
    }
    assert scan_pr_create(command, expected_base="master").kind in {
        ScanKind.PR_CREATE,
        ScanKind.AMBIGUOUS_CANDIDATE,
    }


def test_builtin_pr_create_alias_is_never_treated_as_unrelated():
    command = "gh pr new --base master"

    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


@pytest.mark.parametrize(
    "command",
    [
        "coproc gh pr create --base master",
        "coproc { gh pr create --base master; }",
        "coproc PR_JOB { gh pr create --base master; }",
    ],
)
def test_bash_coproc_candidates_are_not_ignored(command):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


def test_bash_coproc_argument_data_remains_unrelated():
    assert scan_pr_create("coproc bash") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "SHELL_STDIN_SCRIPT"
    )
    assert scan_pr_create("coproc printf '%s' 'gh pr create --base master'").kind is (
        ScanKind.NO_MATCH
    )


@pytest.mark.parametrize(
    "command",
    [
        'FOO="${VALUE@P}" gh pr create --base master',
        'env FOO="${VALUE@P}" gh pr create --base master',
    ],
)
def test_bound_candidate_rejects_dynamic_leading_assignments(command):
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


def test_quote_removed_executable_survives_token_limit_fallback():
    command = "X=x " * (MAX_TOKENS - 2)
    command += r"\g\h pr create --base master"

    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "TOKEN_LIMIT"
    )


@pytest.mark.parametrize(
    "tail",
    [
        r"exec -- \g\h pr create --base master",
        r"time -p \g\h pr create --base master",
        r"exec -- command -p \g\h pr create --base master",
        r"time -p env -- \g\h pr create --base master",
    ],
)
def test_wrapped_executable_survives_token_limit_fallback(tail):
    command = "X=x " * MAX_TOKENS + tail

    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "TOKEN_LIMIT"
    )


@pytest.mark.parametrize(
    "tail",
    [
        "timeout 2 /usr/bin/gh pr create --base master",
        "taskset 0x1 /usr/bin/gh pr create --base master",
        "chrt --idle 0 /usr/bin/gh pr create --base master",
        "ionice --class 3 /usr/bin/gh pr create --base master",
        "builtin command /usr/bin/gh pr create --base master",
        "builtin exec /usr/bin/gh pr create --base master",
    ],
)
def test_transparent_execution_launchers_survive_token_limit_fallback(tail):
    command = "X=x " * MAX_TOKENS + tail

    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "TOKEN_LIMIT"
    )


@pytest.mark.parametrize(
    "tail",
    [
        "coproc gh pr create --base master",
        "coproc { gh pr create --base master; }",
        "coproc PR_JOB { gh pr create --base master; }",
    ],
)
def test_bash_coproc_survives_token_limit_fallback(tail):
    command = "X=x " * MAX_TOKENS + tail

    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "TOKEN_LIMIT"
    )


@pytest.mark.parametrize(
    "tail",
    [
        "$COMMAND gh pr create --base master",
        "command $OPTS gh pr create --base master",
        "env $OPTS gh pr create --base master",
        "exec $OPTS gh pr create --base master",
        "time $OPTS gh pr create --base master",
        "bash $OPTS gh pr create --base master",
    ],
)
def test_dynamic_wrapper_boundary_survives_token_limit_fallback(tail):
    command = "X=x " * MAX_TOKENS + tail

    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "TOKEN_LIMIT"
    )


@pytest.mark.parametrize(
    "tail",
    [
        r"env -S 'gh\_pr\_create\_--base\_master'",
        r"env --split-string='gh\_pr\_create\_--base\_master'",
        r"env -S 'gh\cignored' pr create --base master",
        r"env --split-string='gh\cignored' pr create --base master",
        # The split command's arguments; no command is exempt as data any more.
        r"env --split-string='printf' gh pr create --base master",
    ],
)
def test_env_split_candidate_survives_token_limit_fallback(tail):
    command = "X=x " * MAX_TOKENS + tail

    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "TOKEN_LIMIT"
    )


@pytest.mark.parametrize(
    "tail",
    [
        "exec -a gh printf pr create --base master",
        "/usr/bin/time -f gh printf pr create --base master",
        "/usr/bin/time --format 'gh pr create' printf done",
        r"env -S 'printf\_%s\_okay'",
    ],
)
def test_wrapper_option_data_stays_ignored_at_token_limit(tail):
    command = "X=x " * MAX_TOKENS + tail

    assert scan_pr_create(command) == ScanResult(ScanKind.NO_MATCH, "TOKEN_LIMIT")


@pytest.mark.parametrize(
    "command",
    [
        "echo 'gh pr create'",
        'printf "%s\\n" "gh pr create"',
        "true # gh pr create",
        "cat <<'EOF'\ngh pr create\nEOF\n",
        "cat <<-EOF\n\tgh pr create\n\tEOF\n",
        "cat <<A <<'B'\ngh pr create\nA\ngh pr create\nB\n",
        "rg 'gh pr create' docs",
        "gh pr view",
        "gh issue create",
        "echo gh > 'pr create'",
        "echo > gh pr create",
        "echo '$(gh pr create)'",
        "gh\npr create",
        "X=gh pr create",
        "bash -c gh pr create",
        "bash -c $'printf\\nx'",
        "echo './gh\npr create'",
        "echo 'gh\x01pr create'",
        "true;\rgh pr create",
        "touch 'file\ngh pr create'",
        "touch $'file\\ngh pr create'",
        "printf $'gh pr create'",
        "exec -a gh printf pr create",
        "/usr/bin/time -f gh printf pr create",
        "/usr/bin/time --format 'gh pr create' printf done",
        "gh --repo owner/repo issue create",
        "env -u",
    ],
)
def test_ignores_data_and_non_create_subcommands(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH


@pytest.mark.parametrize(
    "command",
    [
        "gh --repo owner/repo pr create",
        "gh --repo=owner/repo pr create",
        "gh -R owner/repo pr create",
        "gh -Rowner/repo pr create",
        "gh --hostname github.example pr create",
        "gh --config /tmp/gh.yml pr create",
        "gh --help --version pr create",
    ],
)
def test_skips_only_supported_gh_global_options(command):
    assert scan_pr_create(command).kind is ScanKind.PR_CREATE


@pytest.mark.parametrize(
    "command",
    [
        "gh pr create",
        "gh pr create --base other",
        "gh pr create --base master --base master",
        'gh pr create --base "$BASE"',
        "GH_REPO=other/repo gh pr create --base master",
        "GH_REPO=other/repo bash -c 'gh pr create --base master'",
        "env GH_HOST=github.example gh pr create --base master",
        "gh --repo other/repo pr create --base master",
        "gh -Rother/repo pr create --base master",
        "gh pr create --base master -Rother/repo",
        "gh pr create --base master --head other:branch",
        "gh pr create --base master -Hother:branch",
        "time gh pr create --base other",
    ],
)
def test_target_binding_rejects_unbound_pr_command(command):
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


@pytest.mark.parametrize(
    "command",
    [
        "PATH=/usr/bin:/bin /usr/bin/gh pr create --base master --fill",
        "PATH=/usr/bin:/bin /usr/bin/gh pr create --base=master --draft",
        "PATH=/usr/bin:/bin /usr/bin/gh pr create -B master --title title",
        "PATH=/usr/bin:/bin /usr/bin/gh pr create -Bmaster --body body",
    ],
)
def test_target_binding_accepts_literal_matching_base(command):
    assert scan_pr_create(command, expected_base="master").kind is ScanKind.PR_CREATE


@pytest.mark.parametrize(
    "command",
    [
        "/usr/bin/gh pr create --base master",
        "gh pr create --base master",
        "/tmp/gh pr create --base master",
        "/tmp/env /usr/bin/gh pr create --base master",
        "/tmp/command /usr/bin/gh pr create --base master",
        "PATH=/tmp gh pr create --base master",
        "LD_PRELOAD=/tmp/interpose.so /usr/bin/gh pr create --base master",
        "env LD_LIBRARY_PATH=/tmp gh pr create --base master",
    ],
)
def test_bound_candidate_rejects_untrusted_gh_resolution(command):
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


@pytest.mark.parametrize(
    "command",
    [
        "HOME=/tmp/alternate PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
        "XDG_CONFIG_HOME=/tmp/alternate PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
        "FOO=bar PATH=/usr/bin:/bin /usr/bin/gh pr create --base master",
    ],
)
def test_bound_candidate_requires_path_as_the_only_leading_assignment(command):
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


@pytest.mark.parametrize(
    "command",
    [
        "PATH+=:/tmp /usr/bin/gh pr create --base master",
        "PATH=/usr/bin:/bin PATH+=:/tmp /usr/bin/gh pr create --base master",
        "GIT_DIR+=suffix /usr/bin/gh pr create --base master",
    ],
)
def test_augmented_assignments_cannot_hide_bound_candidates(command):
    assert scan_pr_create(command).kind is not ScanKind.NO_MATCH
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


def test_augmented_assignment_candidate_survives_token_limit_fallback():
    command = "X=x " * MAX_TOKENS + (
        "PATH+=:/tmp /usr/bin/gh pr create --base master"
    )

    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "TOKEN_LIMIT"
    )


@pytest.mark.parametrize(
    "command",
    [
        r"env -S 'gh\_pr\_create\_--base\_master'",
        r"env --split-string='gh\_pr\_create\_--base\_master'",
        r"env -S'gh\_pr\_create\_--base\_master'",
        "env -S '${X} --base master'",
        "env --split-string='${X} pr create --base master'",
        "env -S${X}",
        "env --split-string=${X}",
    ],
)
def test_gnu_env_split_string_transformations_are_ambiguous(command):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE


@pytest.mark.parametrize(
    "command",
    [
        r"env -S 'printf\_%s\_okay'",
        r"env -vS 'printf\_%s\_okay'",
        r"env -iv -S 'printf\_%s\_okay'",
        r"env --unset OLD --debug --s='printf\_%s\_okay'",
        r"env --s='printf\_%s\_okay'",
        r"env --split-str='printf\_%s\_okay'",
    ],
)
def test_unrelated_literal_env_split_string_remains_no_match(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH


def test_repeated_empty_env_split_strings_cannot_exhaust_candidate_scan():
    command = "env " + "-S '' " * (MAX_RECURSION + 1)
    command += "-S 'gh pr create --base master'"

    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE


@pytest.mark.parametrize(
    "command",
    [
        "env G'H'_REPO=other/repo gh pr create --base master",
        r"env G\H_REPO=other/repo gh pr create --base master",
        r"env G$'\x48'_REPO=other/repo gh pr create --base master",
    ],
)
def test_quote_removed_target_assignment_names_are_rejected(command):
    assert scan_pr_create(command, expected_base="master") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "TARGET_OVERRIDE"
    )


@pytest.mark.parametrize(
    "command",
    [
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=url.other.insteadOf "
        "GIT_CONFIG_VALUE_0=origin gh pr create --base master",
        "env GIT_CONFIG_PARAMETERS=x gh pr create --base master",
    ],
)
def test_git_configuration_assignments_are_target_overrides(command):
    assert scan_pr_create(command, expected_base="master") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "TARGET_OVERRIDE"
    )


def test_other_git_execution_environment_is_a_target_override():
    assert scan_pr_create(
        "GIT_SSH_COMMAND=helper gh pr create --base master",
        expected_base="master",
    ) == ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "TARGET_OVERRIDE")


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'gh pr create --base master'",
        "BASH_ENV=/tmp/startup bash -c 'gh pr create --base master'",
        "bash -lc 'gh pr create --base master'",
        "dash -ec 'gh pr create --base master'",
    ],
)
def test_bound_shell_command_envelopes_are_unsafe(command):
    assert scan_pr_create(command, expected_base="master") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "UNSAFE_PR_CONTEXT"
    )


@pytest.mark.parametrize(
    "command",
    [
        "env -vS 'gh pr create --base master'",
        "env -iS 'gh pr create --base master'",
        "env -ivS 'gh pr create --base master'",
        "env -vS'gh pr create --base master'",
        "env -iv -S 'gh pr create --base master'",
        "env -vuOLD -S 'gh pr create --base master'",
        "env --unset OLD --debug --s='gh pr create --base master'",
        "env --split-string= gh pr create --base master",
        "env -S '' -S 'gh pr create --base master'",
        "env --split-string= --s='gh pr create --base master'",
        "env --s='gh pr create --base master'",
        "env --split-str='gh pr create --base master'",
        "env -S 'gh' pr create --base master",
        "bash -O extglob -c 'gh pr create --base master'",
        "bash -eO extglob -c 'gh pr create --base master'",
        "bash -o posix -c 'gh pr create --base master'",
        "bash -ro posix -c 'gh pr create --base master'",
        "bash +O extglob -c 'gh pr create --base master'",
        "gh pr --repo owner/repository create --base master",
        "gh pr -Rowner/repository create --base master",
    ],
)
def test_round_two_bypasses_are_rejected_under_target_binding(command):
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


@pytest.mark.parametrize(
    "command",
    [
        'gh pr create --base master --body "$BODY"',
    ],
)
def test_bound_dynamic_content_values_are_rejected(command):
    assert scan_pr_create(command, expected_base="master") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "DYNAMIC_PR_ARGUMENT"
    )


# `@P` runs code from the value, so the expansion refuses the command before
# its argument is read.
@pytest.mark.parametrize(
    "command",
    [
        'gh pr create --base master --title "${VALUE@P}"',
        'gh pr create --base master --title="${VALUE@P}"',
        'gh pr create --base master -t"${VALUE@P}"',
    ],
)
def test_prompt_expansion_in_a_bound_value_is_refused(command):
    assert scan_pr_create(command, expected_base="master") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "UNMODELED_EXPANSION"
    )


@pytest.mark.parametrize(
    "command",
    [
        "gh pr create --base master --{head,head}=other",
        "gh pr create --base master --he*=other",
        "gh pr create --ba{se,se} master",
        "gh pr create --base ma*",
    ],
)
def test_bound_shell_expansion_in_candidate_arguments_is_rejected(command):
    assert scan_pr_create(command, expected_base="master").kind is (
        ScanKind.AMBIGUOUS_CANDIDATE
    )


@pytest.mark.parametrize(
    "command",
    [
        "env --future gh pr create",
        "env -Z gh pr create",
        "command -v gh pr create",
        "gh --future pr create",
        "gh --repo",
    ],
)
def test_unknown_or_incomplete_wrapper_and_global_options_are_ambiguous(command):
    result = scan_pr_create(command)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason is not None


def test_unclosed_candidate_is_ambiguous_but_unrelated_unclosed_quote_is_not():
    assert scan_pr_create("gh pr create '").kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert scan_pr_create("printf '").kind is ScanKind.NO_MATCH


@pytest.mark.parametrize(
    "command",
    [
        "echo $(gh pr create",
        "echo `gh pr create",
    ],
)
def test_malformed_executable_substitution_with_candidate_is_ambiguous(command):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("echo $('gh pr create'", ScanKind.AMBIGUOUS_CANDIDATE),
        ("echo `printf '%s' 'gh pr create'", ScanKind.AMBIGUOUS_CANDIDATE),
        ("cat <<EOF\ngh pr create", ScanKind.NO_MATCH),
    ],
)
def test_incomplete_input_respects_expansion_context(command, kind):
    assert scan_pr_create(command).kind is kind


def test_command_byte_limit_is_exact_and_utf8_based():
    prefix = "gh pr create #"
    at_limit = prefix + "x" * (MAX_COMMAND_BYTES - len(prefix))
    over_limit = at_limit + "x"

    assert len(at_limit.encode("utf-8")) == MAX_COMMAND_BYTES
    assert scan_pr_create(at_limit).kind is ScanKind.PR_CREATE
    result = scan_pr_create(over_limit)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "COMMAND_LIMIT"

    unicode_prefix = "printf #"
    unrelated = unicode_prefix + "é" * (
        (MAX_COMMAND_BYTES - len(unicode_prefix)) // 2 + 1
    )
    result = scan_pr_create(unrelated)
    assert result.kind is ScanKind.NO_MATCH
    assert result.reason == "COMMAND_LIMIT"

    quoted_data = "echo 'gh pr create " + "x" * MAX_COMMAND_BYTES + "'"
    result = scan_pr_create(quoted_data)
    assert result.kind is ScanKind.NO_MATCH
    assert result.reason == "COMMAND_LIMIT"


def test_token_limit_is_exact():
    at_limit = "gh pr create " + " ".join(["arg"] * (MAX_TOKENS - 3))
    over_limit = at_limit + " extra"
    unrelated = "printf " + " ".join(["arg"] * MAX_TOKENS)
    # printf may run its words once redefined, so only a quoted string is data.
    argument_candidate = unrelated + " gh pr create"
    quoted_data = unrelated + " 'gh pr create'"
    late_candidate = "printf " + " ".join(["arg"] * MAX_TOKENS) + "; gh pr create"

    assert scan_pr_create(at_limit).kind is ScanKind.PR_CREATE
    result = scan_pr_create(over_limit)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "TOKEN_LIMIT"
    result = scan_pr_create(unrelated)
    assert result.kind is ScanKind.NO_MATCH
    assert result.reason == "TOKEN_LIMIT"
    result = scan_pr_create(argument_candidate)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "TOKEN_LIMIT"
    result = scan_pr_create(quoted_data)
    assert result.kind is ScanKind.NO_MATCH
    assert result.reason == "TOKEN_LIMIT"
    result = scan_pr_create(late_candidate)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "TOKEN_LIMIT"


def test_recursion_depth_17_is_bounded_not_executed():
    at_limit = "$(" * MAX_RECURSION + "gh pr create" + ")" * MAX_RECURSION
    too_deep = "$(" + at_limit + ")"
    unrelated = "$(" * (MAX_RECURSION + 1) + "printf x" + ")" * (MAX_RECURSION + 1)
    quoted_data = '"$(' * (MAX_RECURSION + 1) + "printf notes" + ')"' * (MAX_RECURSION + 1)

    assert scan_pr_create(at_limit) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "UNSAFE_PR_CONTEXT"
    )
    result = scan_pr_create(too_deep)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "RECURSION_LIMIT"
    result = scan_pr_create(unrelated)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "RECURSION_LIMIT"
    result = scan_pr_create(quoted_data)
    assert result.kind is ScanKind.NO_MATCH
    assert result.reason == "RECURSION_LIMIT"


def test_candidate_hint_is_bounded_for_extreme_depth_and_token_volume():
    extreme_depth = 5_000
    deep_candidate = "$(" * extreme_depth + "gh pr create" + ")" * extreme_depth
    deep_data = "$(" * extreme_depth + "printf x" + ")" * extreme_depth
    token_heavy_candidate = "x;" * 20_000 + "gh pr create"
    token_heavy_data = "x;" * 20_000 + "printf '%s' 'gh pr create'"

    result = scan_pr_create(deep_candidate)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "RECURSION_LIMIT"
    result = scan_pr_create(deep_data)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "RECURSION_LIMIT"
    result = scan_pr_create(token_heavy_candidate)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "TOKEN_LIMIT"
    result = scan_pr_create(token_heavy_data)
    assert result.kind is ScanKind.NO_MATCH
    assert result.reason == "TOKEN_LIMIT"


def test_deep_hint_preserves_parent_state_after_quoted_substitution():
    nesting = MAX_RECURSION + 3
    prefix = "$(" * nesting
    suffix = ")" * nesting
    candidate = prefix + 'FOO="$(printf x)" gh pr create' + suffix
    quoted_data = '"$(' * nesting + 'echo "$(printf x)"' + ')"' * nesting
    command_shell = prefix + 'FOO="$(printf x)" bash' + suffix

    result = scan_pr_create(candidate)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "RECURSION_LIMIT"
    result = scan_pr_create(quoted_data)
    assert result.kind is ScanKind.NO_MATCH
    assert result.reason == "RECURSION_LIMIT"
    # Read after the assignment, bash is the command and reads stdin.
    result = scan_pr_create(command_shell)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "RECURSION_LIMIT"


@pytest.mark.parametrize("redirection", ["2>/tmp/x", "3>>/tmp/x"])
def test_token_limited_hint_skips_numeric_fd_redirection(redirection):
    exhausted = "x;" * MAX_TOKENS
    candidate = f"{exhausted}{redirection} gh pr create"
    command_shell = f"{exhausted}{redirection} bash"

    result = scan_pr_create(candidate)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "TOKEN_LIMIT"
    # Read after the redirection, bash is the command and reads stdin.
    result = scan_pr_create(command_shell)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert result.reason == "TOKEN_LIMIT"


def test_deep_backtick_child_preserves_outer_argument_context():
    command = (
        "echo "
        + '"$(' * (MAX_RECURSION + 1)
        + '"`printf "%s" "$(printf x)"`"'
        + ')"' * (MAX_RECURSION + 1)
        + " bash"
    )

    # An argument `bash` is data; read in command position it would read stdin.
    assert scan_pr_create(command) == ScanResult(ScanKind.NO_MATCH, "RECURSION_LIMIT")


def test_escaped_digit_is_not_a_numeric_fd_hint():
    # "bash -c 'gh pr create'" is a candidate only when it runs as the command,
    # so the result tells whether "\2" was read as a word or as an fd number.
    command = ("x;" * MAX_TOKENS) + r"\2>/tmp/x bash -c 'gh pr create'"
    unescaped = ("x;" * MAX_TOKENS) + "2>/tmp/x bash -c 'gh pr create'"

    assert scan_pr_create(command) == ScanResult(ScanKind.NO_MATCH, "TOKEN_LIMIT")
    assert scan_pr_create(unescaped) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "TOKEN_LIMIT"
    )


@pytest.mark.parametrize(
    "command",
    [
        "echo &>gh pr create",
        "echo &>>'gh pr create'",
    ],
)
def test_bash_compound_redirection_operand_and_following_words_are_data(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH


@pytest.mark.parametrize("command", ["echo &>out gh pr create", "echo &>>out gh pr create"])
def test_words_after_a_bash_compound_redirection_operand_are_arguments(command):
    # They are echo's arguments, which a redefined echo may run. Read as `&` then
    # `>out`, they would form a candidate with a redirection instead.
    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "UNKNOWN_LAUNCHER"
    )


def test_command_after_bash_compound_redirection_is_unsafe_context():
    assert scan_pr_create("echo &>out; gh pr create") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "UNSAFE_PR_CONTEXT"
    )


@pytest.mark.parametrize(
    "command",
    [
        'echo "$((gh pr create))"',
        "((gh pr create))",
    ],
)
def test_arithmetic_text_is_not_an_executable_command_context(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH


@pytest.mark.parametrize(
    "command",
    [
        "echo $(( $(gh pr create) + 1 ))",
        "(( $(gh pr create) ))",
    ],
)
def test_command_substitution_inside_arithmetic_is_unsafe_context(command):
    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "UNSAFE_PR_CONTEXT"
    )


def test_comment_cannot_supply_a_redirection_operand():
    candidate = scan_pr_create("gh pr create > # missing operand")
    unrelated = scan_pr_create("printf > # missing operand")

    assert candidate.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert candidate.reason == "PARSE_ERROR"
    assert unrelated.kind is ScanKind.NO_MATCH
    assert unrelated.reason == "PARSE_ERROR"


@pytest.mark.parametrize("command", [None, b"gh pr create", "gh\x00pr create"])
def test_non_strings_and_nul_are_deterministic_no_match(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH


# Issue #287 (unit A): non-literal gh behind launchers and wrappers, the
# `new` alias after an expansion or unknown option, glob words that cannot
# name pr/create/new, and scan time bounded in the word count.


@pytest.mark.parametrize(
    "command",
    [
        "rtk $GH pr create --base master",
        "rtk /usr/bin/g[h] pr create --base master",
        "rtk {gh,} pr create --base master",
        "rtk $GH pr --title t create",
        "nohup $GH pr create",
        "sudo g? pr create",
        "r?k $GH pr create",
        "$L $GH pr create",
        "nice $GH pr create",
        "stdbuf -o0 $GH pr create",
        "setsid g? pr create",
        "sh -c x $GH pr create",
        "command -x $GH pr create",
        "env -x $GH pr create",
        "rtk * pr create",
        "rtk g? pr x* create",
        pytest.param("rtk " + "$a " * 2000 + "pr create", id="rtk-2000-vars-pr-create"),
        "$GH --repo o/r pr create",
        "exec $GH --repo o/r pr create",
        "rtk $GH --repo o/r pr create",
        "rtk {f..h}{g..h} pr create",
        "rtk {x,{z,gh}} pr create",
        "rtk {a,b,c,d,e,f,g,h}{a,b,c,d,e,f,g,h}{a,b} pr create",
        r"rtk \${x,/gh} pr create",
        "rtk '$'{x,/gh} pr create",
        r"rtk /usr/bin/[\${x,g]h} pr create",
    ],
)
def test_non_literal_gh_after_launcher_or_wrapper_is_ambiguous(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


@pytest.mark.parametrize(
    "command",
    [
        "gh x* pr new",
        "$GH pr new",
        "gh pr --title t new",
        "rtk gh pr --title t new",
        "gh --unknown pr new",
        "gh --unknown pr --title t create",
        "gh $((-1)) x pr new",
    ],
)
def test_pr_create_after_expansion_or_unknown_option_is_ambiguous(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


@pytest.mark.parametrize(
    "command",
    [
        "gh {pr,create} {--base,master}",
        "gh {pr,create} {--fill,--draft}",
        "rtk gh {pr,create} {--fill,--draft}",
        "$GH {pr,create} {--fill,--draft}",
        "gh {pr,create} --base master",
        "rtk gh {pr,create}",
        "rtk {gh,pr} create",
        "{gh,pr,create}",
    ],
)
def test_words_that_expand_to_several_words_can_fill_several_roles(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


@pytest.mark.parametrize(
    "command",
    [
        "gh -R {o/r,pr,create}",
        "gh -R {o/r,pr} create",
        "gh --repo {o/r,pr,create} --base master",
        "gh pr -R {o/r,create}",
        "gh pr --repo {o/r,new}",
        "env -u {X,gh} pr create",
        "nice -n {5,gh} pr create",
        "bash -c {'gh pr create',x}",
        "bash -c {x,'gh pr create'}",
        "sh -c {'gh pr create',}",
        "bash {-c,'gh pr create'}",
        "eval {'gh pr create',x}",
    ],
)
def test_brace_alternatives_can_spill_out_of_a_value_or_script(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


@pytest.mark.parametrize(
    "command",
    [
        "gh api repos/{owner}/{repo}/pulls",
        "git show HEAD@{1}",
        "find . -exec ls {} \\;",
        "seq 1 3 | xargs -I{} echo {}",
        "grep -n '{a,b}' README.md",
        "jq '{a: .x, b: .y}' f.json",
        "awk '{print $1, $2}' f",
        'f() { echo "${HOME}"; }; f',
        "a=(1); echo '{a,b}'",
        'cd "${ROOT}/../${NAME}"',
        'cat "${dir}/../${file}"',
        "git diff HEAD@{1}..HEAD@{0}",
        "git log --oneline main@{1}..main@{0}",
    ],
)
def test_braces_that_only_print_or_stay_literal_are_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)


@pytest.mark.parametrize(
    "command",
    [
        "grep -n gh docs/*.md skills/*/SKILL.md",
        "rg -l gh *.md *.py",
    ],
)
def test_fixed_suffix_globs_do_not_supply_execution_roles(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)


@pytest.mark.parametrize(
    "command",
    [
        "gh pr x* new",
        "gh pr *.md new",
        "rtk gh pr x* new",
        "gh pr x* create",
        "gh pr n*",
        "gh P[R] create",
        "gh pr C*",
        "gh ${X} create",
        "gh $OPTS pr create --base master",
    ],
)
def test_expansions_that_can_name_pr_create_stay_ambiguous(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# Issue #312: every word pathname expansion yields matches its pattern, so a
# static glob is judged by the role automata a single glob word uses, which
# assume nocaseglob and globstar; only the number of words stays open.
@pytest.mark.parametrize(
    "command",
    [
        "ls -d /x/*/ ; grep -n import f",
        "ls commitlint.config.* .commitlintrc* 2>/dev/null",
        'd=$(ls -d /x/*/ 2>/dev/null | tail -1); echo "plugin=$d"',
        "ls -d /tmp/x/issue.* 2>&1 | head -2",
        'for d in /x/archives/*/; do echo "== $d"; ls -la "$d" | head -6; done',
        "ls src/*",
        "cat docs/*",
        "grep -n create src/*",
        "ls [g]h",
        "ls p* c*",
    ],
)
def test_static_globs_that_cannot_form_pr_create_are_no_match(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)
    assert not evaluate_gate(tmp_path, command).block
    # The streaming hint stays conservative: a parse failure elsewhere in the
    # same command, such as a function definition, an array or the byte limit,
    # is still refused.
    assert shell_scan._has_unquoted_candidate_hint(command)


# Each of these holds words that can become gh, pr and create in that order.
@pytest.mark.parametrize(
    "command",
    [
        "ls *",
        "ls g* p* c*",
        "ls G* P[R] C*",
        "ls /usr/bin/?h ?r cr*",
        "ls ~/g* p? c?eate",
        "ls [[:alpha:]]h pr create",
        "ls **/gh pr create",
        "xargs gh pr c*",
        "xargs gh -* pr create",
        "xargs gh x* pr create",
        # bash expands `~-` after `:` in an assignment-like argument to
        # $OLDPWD, which may be /usr/bin/gh.
        "OLDPWD=/usr/bin/gh; echo a=*:~- pr create",
    ],
)
def test_static_globs_that_can_form_pr_create_stay_refused(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is not ScanKind.NO_MATCH, (base, result)
        # The floor scanner refuses most of these on its own; pin the
        # scanner this change relaxed.
        own = shell_scan._scan_own(command, expected_base=base)
        assert own.kind is not ScanKind.NO_MATCH, (base, own)


# A glob among a launcher's own options cannot hide the gh that follows it.
@pytest.mark.parametrize(
    "command",
    [
        "env -u x* gh pr create --base master",
        "exec -a x* gh pr create --base master",
        "time -o x* gh pr create --base master",
        "PATH=/usr/bin:/bin env -u x* /usr/bin/gh pr create --base master",
    ],
)
def test_globs_among_launcher_options_never_pass(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is not ScanKind.NO_MATCH, (base, result)
        own = shell_scan._scan_own(command, expected_base=base)
        assert own.kind is not ScanKind.NO_MATCH, (base, own)
    assert evaluate_gate(tmp_path, command).block


# A launcher takes one word for each option value, so a word there that may
# become no word ($! without a background job, a glob under nullglob) or
# several moves a later word, such as a shell given -c, into the program it
# runs: with $! empty, `exec -a $! -a sh -c ...` runs sh (#312 review A-R1-001).
@pytest.mark.parametrize("word", ["$!", "$?", "s?", "b*", "x*", "*.md"])
@pytest.mark.parametrize(
    "template",
    [
        "exec -a {} -a sh -c 'gh pr create --base master'",
        "env -u {} -u bash -c 'gh pr create --base master'",
        "env -u {} -c 'gh pr create --base master'",
        "env -u {} -u -S 'gh pr create --base master'",
        "env -C {} -u bash -c 'gh pr create --base master'",
        "nice -n {} -n sh -c 'gh pr create --base master'",
        "ionice -c {} -c sh -c 'gh pr create --base master'",
        "stdbuf -o {} -o sh -c 'gh pr create --base master'",
        "sudo -u {} -u sh -c 'gh pr create --base master'",
        "chrt -D {} -D 1 sh -c 'gh pr create --base master'",
    ],
)
def test_launcher_values_that_may_change_word_count_are_refused(
    template, word, tmp_path
):
    command = template.format(word)
    for base in (None, "master"):
        own = shell_scan._scan_own(command, expected_base=base)
        assert own.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, own)
        assert own.reason == "UNKNOWN_LAUNCHER", (base, own)
        assert scan_pr_create(command, expected_base=base).kind is not ScanKind.NO_MATCH
    assert evaluate_gate(tmp_path, command).block


# busybox and toybox run the applet their first word names, and the gate cannot
# tell which applet an expansion names: with a cwd entry `sh`, `busybox s? -c`
# runs the sh applet (#312 review A-R1-002).
@pytest.mark.parametrize(
    "command",
    [
        "busybox s? -c 'gh pr create --base master'",
        "busybox [s]h -c 'gh pr create --base master'",
        "busybox ?h -c 'gh pr create --base master'",
        "busybox s* -c 'gh pr create --base master'",
        "toybox s? -c 'gh pr create --base master'",
        "busybox $! sh -c 'gh pr create --base master'",
        "busybox \"$x\" -c 'gh pr create --base master'",
        "busybox \"$(printf sh)\" -c 'gh pr create --base master'",
    ],
)
def test_multi_call_applet_expansions_are_refused(command, tmp_path):
    for base in (None, "master"):
        own = shell_scan._scan_own(command, expected_base=base)
        assert own.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, own)
        assert own.reason == "UNKNOWN_LAUNCHER", (base, own)
        assert scan_pr_create(command, expected_base=base).kind is not ScanKind.NO_MATCH
    assert evaluate_gate(tmp_path, command).block


# /jhw:task contract blocks, verbatim from jhw-notion release r-54b2253dfa54
# (skills/claude/task.md): the gate lines with the formal start, and the
# temporary start.
_TASK_FORMAL_START_BLOCK = r""""$HOME/.local/bin/jhw-control-host" preflight >/dev/null || exit $?
REPOSITORY_PATH="$(git rev-parse --show-toplevel)" || exit $?
test -n "$REPOSITORY_PATH" || exit 1
"$HOME/.local/bin/jhw-control-host" task start \
  --resolve-from-checkout true \
  --repo-path "$REPOSITORY_PATH" \
  --issue-url 'https://github.com/<owner>/<repo>/issues/<number>' \
  --origin-adapter '<claude|codex|gemini|opencode>' --session '<session-id>'
"""
_TASK_TEMPORARY_START_BLOCK = r"""done_count="${JHW_DONE_COUNT-}"
scope_count="${JHW_SCOPE_COUNT-}"
case "$done_count" in ""|0*|*[!0-9]*) exit 1 ;; esac
case "$scope_count" in ""|0*|*[!0-9]*) exit 1 ;; esac
test -n "${JHW_TEMP_ALIAS-}" || exit 1
test -n "${JHW_TEMP_GOAL-}" || exit 1
test -n "${JHW_ORIGIN_ADAPTER-}" || exit 1
test -n "${JHW_SESSION_VALUE-}" || exit 1

temporary_start_args=(
  task start --resolve-from-checkout true --repo-path "$REPOSITORY_PATH"
  --temp-alias "$JHW_TEMP_ALIAS" --goal "$JHW_TEMP_GOAL"
)
for ((index = 1; index <= done_count; index++)); do
  key="JHW_DONE_$index"
  declare -p "$key" >/dev/null 2>&1 || exit 1
  value="${!key}"
  test -n "$value" || exit 1
  temporary_start_args+=(--done "$value")
done
for ((index = 1; index <= scope_count; index++)); do
  key="JHW_SCOPE_$index"
  declare -p "$key" >/dev/null 2>&1 || exit 1
  value="${!key}"
  test -n "$value" || exit 1
  temporary_start_args+=(--scope "$value")
done
temporary_start_args+=(
  --origin-adapter "$JHW_ORIGIN_ADAPTER" --session "$JHW_SESSION_VALUE"
)
"$HOME/.local/bin/jhw-control-host" "${temporary_start_args[@]}"
"""


# Issue #312: `$?`, `$#`, `$$` and `$!` expand to digits only. `$!` with no
# background job gives no word, and digits in IFS split one into several digit
# or empty words, but none can be gh, pr, create, new or an option.
@pytest.mark.parametrize(
    "command",
    [
        "exit $?",
        "echo $?",
        "true || exit $?",
        "echo $# $$ $!",
        pytest.param(_TASK_FORMAL_START_BLOCK, id="task-formal-start-block"),
    ],
)
def test_digit_parameters_name_no_role(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)
    assert not evaluate_gate(tmp_path, command).block


# Only those four whole words: with a digit in IFS `$?gh` can leave `gh`, and
# the other parameters can hold any text. Arithmetic expansion leaves no text
# behind but can print a negative number, and bash evaluates a variable's
# value there as an expression, which can hold a command substitution.
@pytest.mark.parametrize(
    "command",
    [
        "echo $?gh",
        "echo ${?}",
        "echo $_",
        "echo $0",
        "echo $-",
        "echo $1",
        "echo $*",
        "echo $@",
        "echo $((x))$?",
        "echo $((-1))$?",
        "echo $?$((x))",
    ],
)
def test_other_unquoted_parameters_stay_ambiguous(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# Issue #312 commands that stay refused, with the expansion that can still form
# gh pr create.
@pytest.mark.parametrize(
    ("command", "reason"),
    [
        # `$f` and `$a` are unquoted words of unknown value (`$a` holds command
        # output): `a='gh pr create'` splits into those three words for a
        # command the gate does not model.
        pytest.param(
            "for f in a b; do a=$(sha256sum $f | cut -c1-16); echo $a; done",
            "UNKNOWN_LAUNCHER",
            id="unquoted-unknown-parameters",
        ),
        # Bash expands an alias on `do` before it reads the reserved word, so
        # with `alias do='do env'` the assignment becomes an argument and its
        # command substitution can split into `x=1 gh pr create`.
        pytest.param(
            'for n in a.py b.py; do s=$(git ls-files | grep -E "(^|/)$n$" | head -1); echo "$s"; done',
            "DYNAMIC_PR_ARGUMENT",
            id="assignment-after-do",
        ),
        # `$L` may be `+n`, which turns noexec back off; with no script operand
        # the shell then runs what its stdin carries, which the gate never
        # reads (#294).
        pytest.param('L=/tmp/x.sh; bash -n "$L"', "DYNAMIC_SHELL_SCRIPT", id="dynamic-shell-operand"),
    ],
)
def test_issue_312_commands_that_can_still_form_pr_create(command, reason):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, reason), (base, result)


# Issue #312: a command that assigned a variable one literal word gives an
# unquoted reference exactly one word, so among the arguments of a program that
# runs none of them it is judged as its double-quoted form.
@pytest.mark.parametrize(
    ("command", "quoted"),
    [
        ("B=/x/build; ls $B/sources", 'B=/x/build; ls "$B/sources"'),
        ("B=/x/build; grep -rn KEY ${B}/conf", 'B=/x/build; grep -rn KEY "${B}/conf"'),
        ('B="/x/build"\ncat $B/a $B/b $B/c | head -3', 'B="/x/build"\ncat "$B/a" "$B/b" "$B/c" | head -3'),
        ("S=/x; F=$S/a.txt; cat $F", 'S=/x; F="$S/a.txt"; cat "$F"'),
        ("A=1 B=/y; cat $A $B", 'A=1 B=/y; cat "$A" "$B"'),
        ("cd /x\nB=/y; ls $B/z", 'cd /x\nB=/y; ls "$B/z"'),
        ("N=312; gh pr view $N", 'N=312; gh pr view "$N"'),
        ("N=312; /usr/bin/gh pr view $N", 'N=312; /usr/bin/gh pr view "$N"'),
        ("N=9; gh run view $N --log | tee log", 'N=9; gh run view "$N" --log | tee log'),
        ("B=/x; ls $B/new; cat $B/create", 'B=/x; ls "$B/new"; cat "$B/create"'),
        ('B=/x; n=$(ls $B | wc -l); echo "$n"', 'B=/x; n=$(ls "$B" | wc -l); echo "$n"'),
        ("B=/x; for i in 1 2; do cat $B/a; done", 'B=/x; for i in 1 2; do cat "$B/a"; done'),
        ("(B=/x; ls $B/y)", '(B=/x; ls "$B/y")'),
        ("echo a && (echo b)\nB=/x; ls $B", 'echo a && (echo b)\nB=/x; ls "$B"'),
        ("B=/x; ls -l \\\n  $B/y", 'B=/x; ls -l \\\n  "$B/y"'),
        ("B=/x; git add . $B/y", 'B=/x; git add . "$B/y"'),
        ("B=/x; git -C $B log --oneline", 'B=/x; git -C "$B" log --oneline'),
        ("B=/x; git --no-pager -C $B diff $B/y", 'B=/x; git --no-pager -C "$B" diff "$B/y"'),
        ("B=/x; sed -n '3,9p;$p' $B/y", 'B=/x; sed -n \'3,9p;$p\' "$B/y"'),
        ("B=/x; /usr/bin/cp $B/y .", 'B=/x; /usr/bin/cp "$B/y" .'),
        ("B=/x; ./run a; ls $B", 'B=/x; ./run a; ls "$B"'),
        (
            'B=/x; if grep -q a "$Z"; then echo "$Z"; else cat $B/y; fi',
            'B=/x; if grep -q a "$Z"; then echo "$Z"; else cat "$B/y"; fi',
        ),
    ],
)
def test_issue_312_literally_assigned_variable_is_judged_as_quoted(command, quoted, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)
        assert result == scan_pr_create(quoted, expected_base=base)
    assert not evaluate_gate(tmp_path, command).block


# Issue #312: ways the reference is not that one literal word, or is a role word
# of gh pr create. In real bash `cat` prints the words it gets; the
# expected text shows what the gate would miss if it trusted the assignment.
@pytest.mark.parametrize(
    ("command", "words"),
    [
        # The value holds several words, or there are several values.
        ("R='a b c'; cat $R", "3:<a><b><c>"),
        ("R=abc\nR='a b c'; cat $R", "3:<a><b><c>"),
        ("R=abc\nfor i in 1 2; do cat $R; R='a b c'; done", "3:<a><b><c>"),
        # The shell does not run the assignment, or runs it in another process.
        ("R=abc cat $R", "0:<>"),
        ("cat $R; R=abc", "0:<>"),
        ("/bin/false && R=abc; cat $R", "0:<>"),
        ("/bin/true ||\nR=abc; cat $R", "0:<>"),
        ("/bin/false &&\n\nR=abc; cat $R", "0:<>"),
        ("/bin/true |\nR=abc; cat $R", "0:<>"),
        ("/bin/true |&\nR=abc; cat $R", "0:<>"),
        ("R=abc | echo; cat $R", "0:<>"),
        ("R=abc & cat $R", "0:<>"),
        ("R=abc && /bin/true & cat $R", "0:<>"),
        ("(R=abc); cat $R", "0:<>"),
        ("while /bin/false; do echo\nR=abc; done; cat $R", "0:<>"),
        ("if /bin/false; then echo\nR=abc\nfi\ncat $R", "0:<>"),
        # An error makes bash drop the rest of the line, the assignment included.
        # Bash 5.2 and later end the shell there, so cat does not run at all.
        ("echo $(if); AB=abc\ncat $AB", "0:<>"),
        ("B=$(if) AB=abc\ncat $AB", "0:<>"),
        ("UID=1\nAB=abc; UID=1; B=abc\ncat $B", "0:<>"),
        # A builtin changes the variable, or IFS, which the text may not name.
        ("R=abc; unset R; cat $R", "0:<>"),
        ("R=abc; read 'R' <<< 'a b c'; cat $R", "3:<a><b><c>"),
        ("AB=abc; read A\"B\" <<< 'a b c'; cat $AB", "3:<a><b><c>"),
        ("AB=abc; read do A\"B\" <<< 'x a b c'; cat $AB", "3:<a><b><c>"),
        ("P=A; AB=abc; read ${P}B <<< 'a b c'; cat $AB", "3:<a><b><c>"),
        ("P=I; R=a/b/c; printf -v ${P}FS /; cat $R", "3:<a><b><c>"),
        ("P=I; R=a/b/c; export ${P}FS=/; cat $R", "3:<a><b><c>"),
        ("P=A; AB=abc; declare -n X=${P}B; X='a b c'; cat $AB", "3:<a><b><c>"),
        ("W=read; P=A; AB=abc; $W ${P}B <<< 'a b c'; cat $AB", "3:<a><b><c>"),
        ("W=read; P=A; AB=abc; command $W ${P}B <<< 'a b c'; cat $AB", "3:<a><b><c>"),
        ("BASH_COMPAT=4.3; shopt -s compat42; cat $BASH_COMPAT", "1:<42>"),
        ("IGNOREEOF=abc; set +o ignoreeof; cat $IGNOREEOF", "0:<>"),
        ("AB=abc; . ./lib.sh; cat $AB", "3:<a><b><c>"),
        ("AB=abc; time -p . ./lib.sh; cat $AB", "3:<a><b><c>"),
        ("AB=abc; jobs -x . ./lib.sh; cat $AB", "3:<a><b><c>"),
        # The command's name is unknown.
        (
            "AB=abc\nW=$(echo read); P=$(echo A-B | tr -d -); \"$W\" \"$P\" <<< 'a b c'; cat $AB",
            "3:<a><b><c>",
        ),
        # The command starts inside a statement, after a reserved word.
        ("AB=abc; if { echo; } then . ./lib.sh; fi; cat $AB", "3:<a><b><c>"),
        ("AB=abc; if if /bin/true; then echo; fi then . ./lib.sh; fi; cat $AB", "3:<a><b><c>"),
        ("AB=abc; for i do . ./lib.sh; done; cat $AB", "3:<a><b><c>"),
        ("AB=abc; ! . ./lib.sh; cat $AB", "3:<a><b><c>"),
        # A line break after a backslash does not always join two lines.
        ("# x\\\nIFS=/\nR=a/b/c; cat $R", "3:<a><b><c>"),
        ("# x\\\nI\\\nFS=/\nR=a/b/c; cat $R", "3:<a><b><c>"),
        ("R=abc\n# x\\\nR='a b c'; cat $R", "3:<a><b><c>"),
        # Bash sets the variable itself, or splits on the IFS the command set.
        ("_=abc; echo 'a b c'; cat $_", "3:<a><b><c>"),
        ("IFS=/\nR=a/b/c; cat $R", "3:<a><b><c>"),
        # Arithmetic evaluates a variable's value as an expression, which can
        # assign IFS an integer.
        ("P=I; X=${P}FS=5\nR=a5bash; ((X)); cat $R", "2:<a><bash>"),
        ("P=I; X=${P}FS=-1\nR=a-b-c; ((X)); cat $R", "3:<a><b><c>"),
        ("P=I; X=${P}FS=5\nR=a5bash; echo \"$[X]\"; cat $R", "2:<a><bash>"),
        ("P=I; X=${P}FS=5\nR=a5bash; echo {Z[X]}>f; cat $R", "2:<a><bash>"),
        ("P=I; X=${P}FS=5\nR=a5bash; Z=abcdef; echo \"${Z:X}\"; cat $R", "2:<a><bash>"),
        ("P=I; X=${P}FS=5\nR=a5bash; [[ X -eq 5 ]]; cat $R", "2:<a><bash>"),
        ("P=I; X=${P}FS=5\nR=a5bash; [ -v 'Z[X]' ]; cat $R", "2:<a><bash>"),
        ("P=I; X=${P}FS=5\nR=a5bash; OPTIND=X; cat $R", "2:<a><bash>"),
        ("P=I; X=${P}FS=5\nR=a5bash; for OPTIND in X; do echo; done; cat $R", "2:<a><bash>"),
        # Each reference is one word, but the words are the PR command.
        ("A=gh; B=pr; C=create; cat $A $B $C", "3:<gh><pr><create>"),
        ('A=gh; B=pr; C=create; cat "$A" "$B" $C', "3:<gh><pr><create>"),
        ("A=/usr/bin/gh; B=pr; C=new; cat $A $B $C", "3:</usr/bin/gh><pr><new>"),
        ("A=g; B=h; C=p; D=r; cat $A$B $C$D ${C}x", "3:<gh><pr><px>"),
    ],
)
def test_issue_312_assignments_that_do_not_settle_a_reference(command, words, tmp_path):
    (tmp_path / "lib.sh").write_text("AB='a b c'\n", encoding="utf-8")
    show = "() { printf '%s:' \"$#\"; printf '<%s>' \"$@\"; echo; }\n"
    ran = subprocess.run(
        ["bash", "--norc", "--noprofile", "-c", f"cat{show}{command}", "bash", "1"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        cwd=tmp_path,
    )
    ended = "$(if)" in command and ran.returncode != 0 and ran.stdout == ""
    assert ended or words in ran.stdout.splitlines(), (ran.stdout, ran.stderr)

    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
    assert evaluate_gate(tmp_path, command).block


# Issue #312: values the gate cannot read off the assignment as one plain word,
# and commands whose effect on variables it cannot read.
@pytest.mark.parametrize(
    "command",
    [
        "R=; cat $R",
        "R='a b'; cat $R",
        "R=/x/*; cat $R",
        "R=~; cat $R",
        "R=$HOME/x; cat $R",
        "R=$(echo a); cat $R",
        "R=`echo a`; cat $R",
        "R=$'a\\x20b'; cat $R",
        "R=abc; cat ${R:-x y}",
        "R=abc; cat $R$Z",
        "R=abc; cat $R*",
        "R=abc; source ./lib.sh; cat $R",
        "R=abc; . ./lib.sh; cat $R",
        "R=abc; trap ./x.sh EXIT; cat $R",
        "R=abc; alias ls='true'; cat $R",
        "R=abc; enable -f ./x.so x; cat $R",
        "R=abc; declare 'BASH_ALIASES[z]=read'; cat $R",
        "R=abc; echo ${Z@P}; cat $R",
        # Read at its place in the command, `$@` would be the `$R` before it.
        'R=abc; cat $R; echo "`cat -n 123 $@`"',
        "R=abc; set -e; cat $R",
        "R=abc; [ -f $R ]",
        "R=abc; printf %s $R",
        "R=abc; while read -r l; do cat $R; done < f",
        "R=abc; export Y=\"$Z\"; cat $R",
        "R=abc; time cat $R",
        "cd /x; R=abc; cat $R",
        "(echo); R=abc; cat $R",
        "R=abc; echo \"$(read x)\"; cat $R",
        "R=abc >/x/y; cat $R",
        # Each value is a role word of gh pr create, which stays refused as a literal is.
        "A=gh; cat $A",
        "A=/x/gh; cat $A",
        "A=pr; cat $A",
        "A=create; cat $A",
        "A=new; cat $A",
    ],
)
def test_issue_312_values_and_commands_the_gate_cannot_read(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# Issue #312: a known value does not name a program, a shell's operand or a word
# of gh's own slots: the rules for these see a word of unknown value.
@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("G=gh; $G pr create --base master", "DYNAMIC_PR_ARGUMENT"),
        ("T=/x/tool.sh; $T pr create --base master", "DYNAMIC_PR_ARGUMENT"),
        ("E=env; $E gh pr create", "DYNAMIC_PR_ARGUMENT"),
        ("E=bash; $E -c 'gh pr create'", "DYNAMIC_PR_ARGUMENT"),
        ("E=bash; echo x | $E", "DYNAMIC_PR_ARGUMENT"),
        ("X=issue; gh $X create", "DYNAMIC_PR_ARGUMENT"),
        ("X=view; gh pr $X", "DYNAMIC_PR_ARGUMENT"),
        ("L=/tmp/x.sh; bash -n $L", "DYNAMIC_SHELL_SCRIPT"),
        ("B=s; busybox $B", "UNKNOWN_LAUNCHER"),
    ],
)
def test_issue_312_an_assigned_value_stays_unknown_to_the_other_rules(command, reason):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, reason), (base, result)


# Issue #312: the number of words is settled only among the arguments of a program
# that runs none of them. In real bash each of these runs gh, through a word that
# is a program itself, or that a program the gate does not know to be safe runs.
@pytest.mark.parametrize(
    "command",
    [
        # The reference is the program, and what it runs may be spelled any way.
        "E=env; $E '-Sgh pr create'",
        "E=env; $E \"-Sbash -c 'gh pr create'\"",
        "E=env; nice $E '-Sgh pr create'",
        "E=env; ./run $E '-Sgh pr create'",
        "D=/usr/bin; $D/env '-Sgh pr create'",
        "E=env; for i in 1; do $E '-Sgh pr create'; done",
        'E=env; H=h; R=r; C=reate; $E "-Sg${H} p${R} c${C}"',
        'E=env; cd .; A=./gh; $E "$A" "$1" "$2"',
        'E=env; $E "$3" "$1" "$2"',
        'E=env; $E "-S$3 $1 $2"',
        "E=env; R=abc; \"$E\" '-Sgh pr create' $R",
        # The reference stands beside a word that the program runs.
        "R=abc; ./run sh -c 'gh pr create' $R",
        'R=abc; ./run sh -c "gh $1 $2 --repo x/gh" $R',
        'H=h; R=r; C=reate; ./run sh -c "g${H} p${R} c${C}" $H',
        'R=abc; ./run sh -c "$3 $1 $2" $R',
        # A listed program runs a word in some of its forms.
        "B=.; git -C $B -c 'alias.x=!gh pr create' x",
        "F=lib.sh; sed '1e gh pr create' $F",
        "F=lib.sh; sed -n 1p $F -e '1e gh pr create'",
        "F=lib.sh; O=-e; sed -n 1p $O '1e gh pr create' $F",
        # A listed name runs another program, or runs one a variable names.
        "R=abc; PATH=.:$PATH; ln -s /usr/bin/env ls; ls '-Sgh pr create' $R",
        "F=lib.sh; GIT_EXTERNAL_DIFF='gh pr create' git diff --no-index $F run",
        "R=abc; ./ls '-Sgh pr create' $R",
        'R=abc\nls() { env "$@"; }\nls "-S$3 $1 $2" $R',
        'R=abc\nif true; then ls() { env "$@"; }; fi\nls "-S$3 $1 $2" $R',
    ],
)
def test_issue_312_a_program_that_may_run_a_word_settles_nothing(command, tmp_path):
    for name, code in (("gh", 'echo "ran $1 $2"'), ("run", 'exec "$@"'), ("lib.sh", ":")):
        (tmp_path / name).write_text(f"#!/bin/sh\n{code}\n", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    if "./ls" in command:
        (tmp_path / "ls").symlink_to("/usr/bin/env")
    ran = subprocess.run(
        ["bash", "--norc", "--noprofile", "-c", command, "bash", "pr", "create", "gh"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        cwd=tmp_path,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
    )
    assert "ran pr create" in ran.stdout.splitlines(), (ran.stdout, ran.stderr)

    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
    assert evaluate_gate(tmp_path, command).block


# Issue #312: programs, and forms of a listed program, that may run a word, start a
# program a variable names, or create a pull request another way.
@pytest.mark.parametrize(
    "command",
    [
        *(
            f"R=abc; {program} $R"
            for program in (
                "xargs", "env", "nice", "sudo", "timeout 5", "find", "awk", "tar xf", "sort",
                "rg", "python3", "npm", "make", "ssh", "curl", "/x/tool.sh", "./cat", "/x/cat",
                "git", "git x", "git -c a.b=c log", "git -p log", "git --exec-path=/x log",
                "git grep a", "git rebase", "git bisect run", "git fetch", "git push",
                "git ls-remote", "git submodule foreach", "git commit", "git clone",
                "gh", "gh api", "gh alias set x", "gh repo clone", "gh extension exec",
                "gh pr", "gh pr checkout", "gh -R a/b pr view",
                "sed", "sed 1p", "sed -n", "sed -n e", "sed -n 1e", "sed -n '1p;e'",
                "sed -n '/a/p'", "sed -n 's/a/b/ep'", "sed -n -f", "sed -i 1p",
            )
        ),
        "S=log; git -C /x \"$Z\" $S",
        "F=x; sed -n 1p \"$Z\" $F",
        "L=ls; B=/x; $L $B",
        "B=/x; for f in $B; do ls; done",
        "GH_BROWSER=x; N=3; gh pr view $N --web",
        "BROWSER=x; N=3; gh pr view $N --web",
        "PAGER=x; B=/x; git -C $B log",
        "EDITOR=x; B=/x; git add -e $B",
        "VISUAL=x; B=/x; git add -e $B",
        "MANPAGER=x; R=--help; git log $R",
        "MANOPT=x; R=--help; git log $R",
        "LESSOPEN=x; R=--help; git log $R",
        "GIT_SEQUENCE_EDITOR=x; B=/x; git -C $B log",
        "R=abc; xargs do ls $R",
        "R=abc\nls() { echo; }\nls $R",
        "R=abc\nfunction ls { echo; }\nls $R",
    ],
)
def test_issue_312_other_programs_settle_nothing(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# Issue #312: the settling pass reads a command whose only builtins are these two.
def test_issue_312_every_other_builtin_is_unread():
    listed = subprocess.run(
        ["bash", "--norc", "--noprofile", "-c", "compgen -b"],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    ).stdout.split()
    assert {"cd", "echo", "read"} <= set(listed)
    assert set(listed) - shell_scan._UNREAD_COMMANDS == {"cd", "echo"}


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("a=x; " + "echo;" * 2000 + " cat $a", id="many-commands"),
        pytest.param("a=x; echo" + " do" * 4000 + "; cat $a", id="many-reserved-words"),
        pytest.param("a=" + "1" * 4000 + "; cat" + " $a" * 4000, id="long-value-in-many-words"),
        pytest.param(
            "a0=xx; " + "".join(f"a{n + 1}=$a{n}$a{n}; " for n in range(200)) + "cat $a200",
            id="doubling-values",
        ),
        pytest.param("a=x; cat " + "$aaaaaaaaaaaaaaaa" * 4000 + "!", id="unread-long-word"),
        pytest.param("a=x; cat " + "$a" * 20000, id="many-references-in-a-word"),
    ],
)
def test_issue_312_settling_references_stays_fast(command):
    start = time.perf_counter()
    scan_pr_create(command, expected_base="master")
    assert time.perf_counter() - start < 1.5


# Issue #317: bash replaces an unquoted tilde prefix with a value the command
# can set: `~` with $HOME, `~-` with $OLDPWD, `~+` with $PWD and `~user` with a
# home directory, at the start of a word and after the `=` or a `:` of an
# assignment-shaped word. The result is one word that is neither split nor
# globbed, so it may be gh, pr, create or an option.
@pytest.mark.parametrize(
    ("command", "reason"),
    [
        pytest.param(
            "OLDPWD=/usr/bin/gh; ~- pr create --base master",
            "DYNAMIC_PR_ARGUMENT",
            id="executable",
        ),
        pytest.param(
            "HOME=/usr/bin/gh; xargs ~ pr create --base master",
            "UNKNOWN_LAUNCHER",
            id="launched-executable",
        ),
        pytest.param("xargs ~root pr create --base master", "UNKNOWN_LAUNCHER", id="home-of-user"),
        # The same reason as `xargs gh $x create`.
        pytest.param("HOME=pr; xargs gh ~ create --base master", "DYNAMIC_PR_ARGUMENT", id="role"),
        # eval parses the expanded value as a command line, as for `eval "$x"`.
        pytest.param("HOME='gh pr create --base master'; eval ~", "UNSAFE_PR_CONTEXT", id="eval"),
        pytest.param(
            "OLDPWD=/usr/bin/gh; xargs a=x:~- pr create --base master",
            "UNKNOWN_LAUNCHER",
            id="after-colon-of-assignment",
        ),
        pytest.param(
            "HOME=/usr/bin/gh; xargs a=~ pr create --base master",
            "UNKNOWN_LAUNCHER",
            id="after-equals-of-assignment",
        ),
    ],
)
def test_issue_317_tilde_prefix_may_name_any_word(command, reason, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, reason), (base, result)
    assert evaluate_gate(tmp_path, command).block
    # bash still runs this line when a later one fails to parse, and then only
    # the hint decides.
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


# The hint's rule for an executable of unknown value, as the parser's: it may be
# gh, so it may not be followed by `pr create`.
@pytest.mark.parametrize(
    "command",
    [
        "OLDPWD=/usr/bin/gh; ~- pr create --base master\necho x)",
        'x=/usr/bin/gh; "$x" pr create --base master\necho x)',
        'x=/usr/bin/gh; "$x" -R o/r pr new\necho x)',
    ],
)
def test_hint_refuses_pr_create_after_an_unknown_executable(command):
    result = scan_pr_create(command, expected_base="master")
    assert (result.kind, result.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


# Issue #317: a tilde word among a shell's options or operands is refused like
# `bash -n "$L"`: `~-` may be `+n`, which turns noexec back off, and the shell
# then runs what its stdin carries (#294).
@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("bash -n ~-", "DYNAMIC_SHELL_SCRIPT"),
        # The same reason as with `bash -n "$L"` behind the pipe.
        ("OLDPWD=+n; echo 'echo STDIN-RAN' | bash -n ~-", "SHELL_STDIN_SCRIPT"),
        ("bash ~-", "DYNAMIC_SHELL_SCRIPT"),
        ("bash -c ~", "DYNAMIC_SHELL_SCRIPT"),
        ("bash a=x:~-", "DYNAMIC_SHELL_SCRIPT"),
        # The same word as `bash "$HOME/bin/x.sh" arg`, which is refused too.
        ("bash ~/bin/x.sh arg", "DYNAMIC_SHELL_SCRIPT"),
    ],
)
def test_issue_317_tilde_shell_operands_are_dynamic(command, reason):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, reason), (base, result)


# Issue #317: the rest of a tilde word stays literal, and bash leaves a tilde
# alone when it is quoted or escaped, inside a word, after the `=` of a word that
# is not an assignment, or after a `:` outside one.
@pytest.mark.parametrize(
    "command",
    [
        "xargs ~/bin/tool pr create --base master",
        'xargs "~" pr create --base master',
        "xargs \\~ pr create --base master",
        "xargs x~ pr create --base master",
        "xargs --opt=~ pr create --base master",
        "xargs x:~ pr create --base master",
        "ls ~/notes.md",
        "cat ~/a ~/b ~/c",
        "source ~/.bashrc",
    ],
)
def test_issue_317_tildes_that_cannot_name_gh_stay_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)


# Issue #317: eval runs the expanded value of its arguments as shell code, so a
# value the scanner cannot know may hold any command, even inside an assignment.
# The hint already refuses these arguments.
@pytest.mark.parametrize(
    "command",
    [
        "HOME='x; gh pr create --base master'; eval a=~",
        "HOME='x; gh pr create --base master'; eval a=x:~",
        "x='1; gh pr create --base master'; eval a=\"$x\"",
        "x='1; gh pr create --base master'; eval \"a=$x\"",
        "x='1; gh pr create --base master'; eval -- a=\"$x\"",
        "x='1; gh pr create --base master'; builtin eval a=\"$x\"",
        "x='1; gh pr create --base master'; command eval a=\"$x\"",
    ],
)
def test_eval_arguments_of_unknown_value_are_unsafe(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "UNSAFE_PR_CONTEXT",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


@pytest.mark.parametrize("command", ["eval a=b", "eval echo hi"])
def test_eval_arguments_of_known_value_stay_no_match(command):
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base).kind is ScanKind.NO_MATCH, base


# Bash in its default mode expands an alias on a reserved word in command
# position (#318): after `alias do='do gh'`, the words after `do` are gh's
# arguments, options included.
_ISSUE_318_RESERVED_WORD_FORMS = [
    "{ -R o/r pr create; }",
    "{ --repo o/r pr create --base master; }",
    "for i in 1; do pr create --base master; done",
    "for i in 1; do -R o/r pr create --base master; done",
    "for i in 1; do pr new --base master; done",
    "if true; then pr create --base master; fi",
    "if true; then -R o/r pr create --base master; fi",
    "if false; then :; else pr create --base master; fi",
    "if false; then :; elif pr create --base master; then :; fi",
    "if pr create --base master; then :; fi",
    "while pr create --base master; do break; done",
    "until pr create --base master; do :; done",
    "! -R o/r pr create --base master",
    "time pr create --base master",
    "coproc pr create --base master",
]

# Bash 5.1.16 expands an alias on each of these reserved words where a command
# starts, and on `fi` and `done` where they close their compound command.
_BASH_RESERVED_WORDS = (
    "!", "case", "coproc", "do", "done", "elif", "else", "esac", "fi", "for",
    "function", "if", "in", "select", "then", "time", "until", "while", "{", "}",
    "[[", "]]",
)
_ISSUE_318_EVERY_RESERVED_WORD_FORMS = [
    form
    for word in _BASH_RESERVED_WORDS
    for form in (
        f"{word} pr create --base master",
        f"{word} -R o/r pr create --base master",
        f"{word} pr new",
    )
] + [
    "if true; then :; fi pr create --base master",
    "for i in 1; do :; done pr create --base master",
]


@pytest.mark.parametrize("command", _ISSUE_318_EVERY_RESERVED_WORD_FORMS)
def test_issue_318_every_reserved_word_alias_may_name_gh(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


@pytest.mark.parametrize("command", _ISSUE_318_EVERY_RESERVED_WORD_FORMS)
def test_issue_318_every_reserved_word_alias_is_a_hinted_candidate(command):
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")
    oversized = scan_pr_create(command + " #" + "x" * MAX_COMMAND_BYTES)
    assert (oversized.kind, oversized.reason) == (
        ScanKind.AMBIGUOUS_CANDIDATE,
        "COMMAND_LIMIT",
    )


@pytest.mark.parametrize("command", _ISSUE_318_RESERVED_WORD_FORMS)
def test_issue_318_reserved_word_alias_may_name_gh(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "DYNAMIC_PR_ARGUMENT",
        ), (base, result)
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


# When the scan fails on another part of the command, or the command is too
# long to scan, the hint alone decides.
@pytest.mark.parametrize(
    "command", _ISSUE_318_RESERVED_WORD_FORMS + ["{ -Ro/r pr create; }"]
)
def test_issue_318_reserved_word_alias_is_a_hinted_candidate(command):
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")
    oversized = scan_pr_create(command + " #" + "x" * MAX_COMMAND_BYTES)
    assert (oversized.kind, oversized.reason) == (
        ScanKind.AMBIGUOUS_CANDIDATE,
        "COMMAND_LIMIT",
    )


@pytest.mark.parametrize(
    "command",
    [
        'for f in a b; do echo "$f"; done',
        "if true; then echo ok; fi",
        "while false; do sleep 1; done",
        "{ ls -la; }",
        "if test -f x; then cat x; else echo none; fi",
        "for i in 1; do echo pr create; done",
        "for f in a.txt; do pr -h title a.txt; done",
        "time ls -la",
        "! grep -q x y",
        '[[ -n "$x" ]] && echo yes',
        "[[ -f a.txt ]]",
        "{ ls; } > out.txt",
        'for i in 1 2 3; do echo "$i"; done > out.txt',
        "if true; then :; fi | cat",
        "time -p make",
        "select x in a b; do break; done",
        "until false; do break; done",
    ],
)
def test_issue_318_reserved_words_that_cannot_name_gh_stay_no_match(command):
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base).kind is ScanKind.NO_MATCH, base
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.NO_MATCH, "PARSE_ERROR")


# Issue #321: bash removes a backslash-newline before it splits words, so a tilde
# after one still follows the `=` or a `:` of an assignment-shaped word.
@pytest.mark.parametrize(
    ("command", "reason"),
    [
        pytest.param(
            "HOME='x; gh pr create --base master'; eval a=\\\n~",
            "UNSAFE_PR_CONTEXT",
            id="eval-after-equals",
        ),
        pytest.param(
            "HOME='x; gh pr create --base master'; eval a=x:\\\n~",
            "UNSAFE_PR_CONTEXT",
            id="eval-after-colon",
        ),
        pytest.param(
            "HOME='x; gh pr create --base master'; eval a=\\\n\\\n~",
            "UNSAFE_PR_CONTEXT",
            id="eval-after-two-continuations",
        ),
        pytest.param(
            "OLDPWD=/usr/bin/gh; xargs a=x:\\\n~- pr create --base master",
            "UNKNOWN_LAUNCHER",
            id="launched-after-colon",
        ),
    ],
)
def test_issue_321_tilde_after_a_line_continuation_may_name_any_word(
    command, reason, tmp_path
):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, reason), (base, result)
    assert evaluate_gate(tmp_path, command).block
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


# Issue #321: a continuation leaves a tilde inside a word literal, and so does an
# escaped backslash before it (`a=x\\` + continuation + `~` is the word `a=x\~`).
@pytest.mark.parametrize(
    "command",
    [
        "xargs x\\\n~ pr create --base master",
        "xargs a=x\\\\\\\n~ pr create --base master",
        "ls \\\n~/notes.md",
    ],
)
def test_issue_321_continued_tildes_that_cannot_name_gh_stay_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.NO_MATCH, "PARSE_ERROR")


# Issue #321: the `(` of a case pattern opens no subshell, so the words after its
# `)` start a command, where an alias on a reserved word (#318), or a shell or
# eval given a script, may run gh. The scanner refuses a case statement, so only
# the hint decides.
@pytest.mark.parametrize(
    "command",
    [
        "case x in (x) do pr create --base master;; esac",
        "case x in (x) bash -c 'gh pr create --base master';; esac",
        "case x in (x) eval 'gh pr create --base master';; esac",
        "case x in (a|x) eval 'gh pr create --base master';; esac",
        "case x in (a) :;; (x) bash -c 'gh pr create --base master';; esac",
        "case x in (x) { pr new; };; esac",
        "case x in (a) :;;& (y) do pr create --base master;; esac",
        "case x in (a) :;& (y) do pr create --base master;; esac",
        "f() { case x in (x) eval 'gh pr create --base master';; esac; }; f",
    ],
)
def test_issue_321_command_after_a_case_pattern_is_a_hinted_candidate(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "PARSE_ERROR",
        ), (base, result)
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


@pytest.mark.parametrize(
    "command",
    [
        'case "$1" in (a) echo one;; (b) ls -la;; esac',
        "(cd x && make) > out.txt",
        "(ls) | cat",
        'for ((i = 0; i < 3; i++)); do echo "$i"; done',
        "((n > 1)) && echo many",
    ],
)
def test_issue_321_commands_after_a_paren_that_cannot_name_gh_stay_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert hinted.kind is ScanKind.NO_MATCH, hinted


# Issue #321: in a non-interactive bash 5.1.16 these builtins run code the gate
# cannot read: `fc` runs a history line (`history -s` stores one), `mapfile -C`
# (also `readarray`) and `compgen -C` run a command string, `compgen -W` expands
# a word list, and `hash -p` makes a name run a path. A word of unknown value may
# be such an option.
@pytest.mark.parametrize(
    "command",
    [
        "history -s 'gh pr create --base master'; fc -s",
        "fc -e - 1",
        "mapfile -C 'gh pr create --base master #' -c 1 a < f.txt",
        "readarray -tC 'gh pr create --base master #' -c 1 a < f.txt",
        'builtin mapfile -C "$cb" a < f.txt',
        "compgen -C 'gh pr create --base master' x",
        "command compgen -W '$(gh pr create --base master)' x",
        "hash -p /usr/bin/gh x; x pr create --base master",
        "o=-C; mapfile \"$o\" 'gh pr create --base master #' a < f.txt",
    ],
)
def test_issue_321_builtins_that_run_unread_code_are_refused(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "UNKNOWN_LAUNCHER",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


@pytest.mark.parametrize(
    "command",
    [
        "mapfile -t lines < f.txt",
        "readarray -t -n 5 lines < f.txt",
        "mapfile -t files < <(git ls-files)",
        "compgen -c gi",
        "compgen -A function",
        "hash -r",
        "hash -t ls",
        "history -s 'echo done'",
        "fc-list",
    ],
)
def test_issue_321_builtins_that_run_no_unread_code_stay_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.NO_MATCH, "PARSE_ERROR")


# Issue #321: a quoted word of unknown value is one argument that may be `pr`,
# `create` or `new`. In a slot of gh's, after gh or after a word that may run gh
# (an executable of unknown value, a launcher, an alias on a reserved word), it
# is refused when a literal role word pairs with it.
@pytest.mark.parametrize(
    "command",
    [
        'x=pr; gh "$x" create --base master',
        'gh pr "$x" --base master',
        'gh -R o/r "$x" create --base master',
        'gh pr -R o/r "$x" --base master',
        'gh "$(echo pr)" create --base master',
        'gh "$1" new',
        'gh "$x"r create --base master',
        'for p in create; do pr "$p" --base master; done',
        'for p in pr; do "$p" create --base master; done',
        '{ pr "$x"; }',
        '"$g" "$x" create --base master',
        '"$g" pr "$x" --base master',
        'xargs gh "$x" create --base master',
        'env gh pr "$x" --base master',
    ],
)
def test_issue_321_quoted_unknown_word_in_a_gh_role_slot_is_refused(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "DYNAMIC_PR_ARGUMENT",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


@pytest.mark.parametrize(
    "command",
    [
        'f() { :; }\nfor p in create; do pr "$p" --base master; done',
        'case x in x) :;; esac; for p in pr; do "$p" create --base master; done',
        'case x in x) "$g" "$x" create --base master;; esac',
        'case x in x) "$g" pr "$x" --base master;; esac',
    ],
)
def test_issue_321_quoted_unknown_role_word_is_a_hinted_candidate(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "PARSE_ERROR",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block


# Two words of unknown value, or one without a literal role word beside it, are
# left to the model's limit: `cat "$(ls)" "$(ls)" "$(ls)"` has the same shape.
@pytest.mark.parametrize(
    "command",
    [
        '"$HOME/.local/bin/jhw-control-host" preflight',
        '"$PY" "$script" "$arg"',
        '"$cmd" "$a" "$b"',
        '"$VENV/bin/python" -m pytest "$t"',
        'cat "$(ls)" "$(ls)" "$(ls)"',
        'for f in a b; do pr -h "$t" "$f"; done',
    ],
)
def test_issue_321_unknown_words_without_a_role_partner_stay_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.NO_MATCH, "PARSE_ERROR")


@pytest.mark.parametrize(
    "command",
    [
        'gh pr view "$n"',
        'gh pr view "$n" --json title',
        'gh pr list --state "$s"',
        'gh pr checks "$n"',
        'gh -R "$r" pr view "$n"',
        'gh pr edit "$n" --title "$t"',
        'gh api "repos/$o/$r/pulls/$n"',
    ],
)
def test_issue_321_gh_reads_with_unknown_operands_stay_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)


# Issue #321: an executable of unknown value may be eval, a shell or another
# command that runs its arguments as code, so a static argument that holds a
# candidate when read as code is refused. Arguments of unknown value after it
# stay outside the model (see the case above).
@pytest.mark.parametrize(
    "command",
    [
        "a=eval; \"$a\" 'gh pr create --base master'",
        "a=bash; \"$a\" -c 'gh pr create --base master'",
        "\"$sh\" -c 'echo hi; gh pr create --base master'",
        "\"$a\" -- 'gh pr create --base master'",
        "\"$a\" 'x=1; gh pr new'",
        "\"$a\" 'x=gh; $x pr create --base master'",
        "\"$a\" '/usr/bin/gh pr create --base master'",
        # eval joins its arguments, so a candidate split across them is one.
        "\"$a\" gh 'pr create --base master'",
        "\"$a\" 'gh pr' create --base master",
    ],
)
def test_issue_321_unknown_executable_with_a_candidate_script_is_refused(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "UNKNOWN_LAUNCHER",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


@pytest.mark.parametrize(
    "command",
    [
        "\"$PY\" -c 'import json; print(json.load(open(\"x.json\")))'",
        "\"$PY\" -I -B -c 'import sys; print(sys.argv)' a b",
        "\"$cmd\" -c 'echo hi'",
        "\"$run\" 'ls -la' docs",
        # A word with no blank or shell syntax names one command at most, and
        # an executable with a fixed `/` cannot be eval.
        "\"$E\" -- bash ./run.sh",
        "\"$HOME/.local/bin/jhw-control-host\" board with pim --for 5m"
        " --purpose \"재부팅 분석(읽기 전용)\" -- bash /tmp/check.sh",
        "\"$VENV/bin/python\" -m pytest -k 'a or b' tests",
        # Code that does not name gh as a word is not read.
        "\"$BX\" run 'for f in /var/log/*; do ls -l $f; done'",
        "\"$BX\" run 'echo high; ls $D'",
        "\"$BX\" run 'cat $F | grep -c gh-pages'",
    ],
)
def test_issue_321_unknown_executable_with_harmless_scripts_stays_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.NO_MATCH, "PARSE_ERROR")


# Issue #321: in the hint a reserved word such as `{` is syntax, not an
# executable of unknown value, so the words after it are not read as scripts.
@pytest.mark.parametrize(
    "command",
    [
        "p() { awk -v a=\"$2\" 'NR>=a {printf \"%d: %s\\n\", NR, $0}' \"$1\" | cut -c1-90; }\np 1 2",
        "m() { sed -E 's/[0-9]+\\.([0-9]+)/x.\\1/g' f; }\nm",
        "{ awk '{print $1}' f; }; case x in x) :;; esac",
    ],
)
def test_issue_321_hint_reads_no_script_after_a_reserved_word(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (ScanKind.NO_MATCH, "PARSE_ERROR"), (
            base,
            result,
        )


# Issue #321: bash runs a trap's action as shell code when the signal or exit
# arrives, so the action is read like eval's arguments, and an action of unknown
# value is refused as eval's is.
@pytest.mark.parametrize(
    "command",
    [
        "trap 'gh pr create --base master' EXIT",
        "x='gh pr create --base master'; trap \"$x\" EXIT",
        "trap -- 'gh pr create --base master' EXIT INT",
        'trap "$cleanup" EXIT',
    ],
)
def test_issue_321_trap_action_is_read_as_code(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "UNSAFE_PR_CONTEXT",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


@pytest.mark.parametrize(
    "command",
    [
        "case x in x) trap 'gh pr create --base master' EXIT;; esac",
        "f() { :; }\ntrap 'gh pr create --base master' EXIT",
    ],
)
def test_issue_321_trap_action_is_a_hinted_candidate(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "PARSE_ERROR",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block


@pytest.mark.parametrize(
    "command",
    [
        "trap 'rm -f \"$tmp\"' EXIT",
        "trap 'rm -rf \"$d\"' EXIT INT TERM",
        "trap - EXIT",
        "trap '' INT",
        "trap -p",
        "trap -p EXIT",
        "trap -l",
        "trap -- 'rm -f x' EXIT",
    ],
)
def test_issue_321_traps_that_run_no_candidate_stay_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.NO_MATCH, "PARSE_ERROR")


# Issue #321: bash exposes the command hash table that `hash -p` writes as the
# array BASH_CMDS, so any word that names it is refused like `hash -p`.
@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("printf -v 'BASH_CMDS[x]' %s /usr/bin/gh; x pr create --base master", "UNKNOWN_LAUNCHER"),
        ("read 'BASH_CMDS[x]' <<< /usr/bin/gh; x pr create --base master", "UNKNOWN_LAUNCHER"),
        ("declare BASH_CMDS[x]=/usr/bin/gh; x pr create --base master", "UNKNOWN_LAUNCHER"),
        ("typeset 'BASH_CMDS[x]=/usr/bin/gh'; x pr create --base master", "UNKNOWN_LAUNCHER"),
        ("BASH_CMDS+=([x]=/usr/bin/gh); x pr create --base master", "PARSE_ERROR"),
        ("BASH_CMDS=([x]=/usr/bin/gh); x pr create --base master", "PARSE_ERROR"),
    ],
)
def test_issue_321_bash_cmds_writers_are_refused(command, reason, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, reason), (base, result)
    assert evaluate_gate(tmp_path, command).block
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


# Issue #321: `builtin` ends its options at `--`, as the scanner's _skip_builtin
# already reads it, so the hint takes the next word as the builtin's name.
@pytest.mark.parametrize(
    "command",
    [
        "history -s 'gh pr create --base master'; builtin -- fc -s; case x in (x) :;; esac",
        "builtin -- mapfile -C 'gh pr create --base master #' -c 1 a < f.txt; case x in (x) :;; esac",
        "builtin -- compgen -W '$(gh pr create --base master)' x; case x in (x) :;; esac",
        "builtin -- eval 'gh pr create --base master'; case x in (x) :;; esac",
    ],
)
def test_issue_321_hint_reads_the_builtin_after_double_dash(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "PARSE_ERROR",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block


def test_issue_321_hint_builtin_after_double_dash_without_a_candidate_stays_no_match():
    command = "builtin -- echo hi; case x in (x) :;; esac"
    result = scan_pr_create(command, expected_base="master")
    assert (result.kind, result.reason) == (ScanKind.NO_MATCH, "PARSE_ERROR")


# Issue #325: a word of unknown value that cannot be one of gh's roles may still
# be one of its options, so the role slot after it is read, with and without the
# next word taken as the option's value.
@pytest.mark.parametrize(
    "command",
    [
        'gh --repo="$r" "$x" create --base master',
        'gh -R"$r" "$x" create --base master',
        'gh pr -R"$r" "$y" --base master',
        'gh pr --repo="$r" "$y" --base master',
        '"$g" -R"$r" "$x" create --base master',
        # With $r empty, -R takes o/r as its value.
        'gh -R"$r" o/r "$y" create --base master',
        'gh "$x"/z "$y" create --base master',
        '"$g" pr -R"$r" "$y" --base master',
        # An option gh does not know may take the next word, as for a literal.
        'gh --repo="$r" "$x" --base=master create',
        'gh -R"$r" "$x" --body b create',
    ],
)
def test_issue_325_unknown_option_before_a_role_slot_is_refused(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "DYNAMIC_PR_ARGUMENT",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


# Issue #325: after literal gh, both role slots may hold words of unknown value.
@pytest.mark.parametrize(
    "command",
    [
        'set -- pr create; gh "$1" "$2" --base master',
        'gh "$x" "$y" --base master',
        'gh -R o/r "$x" "$y"',
        'gh "$x" -R o/r "$y"',
        'gh "$x" --base=master "$y"',
    ],
)
def test_issue_325_unknown_words_in_both_gh_role_slots_are_refused(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "DYNAMIC_PR_ARGUMENT",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block


# Issue #325: an option gh does not know may take the next word, so a role word
# of unknown value after it is read as after a word of unknown value.
@pytest.mark.parametrize(
    "command",
    [
        'gh pr --base master "$y"',
        'gh --base master "$x" "$y"',
    ],
)
def test_issue_325_unknown_literal_option_before_unknown_role_words_is_refused(
    command, tmp_path
):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "UNKNOWN_GH_OPTION",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block


# After a reserved word or `{` an alias may end with gh, but gh is not a literal
# word there, so as for an executable of unknown value (#321) a role word of
# unknown value needs a literal role partner, and an option gh does not know
# ends the path (review-fix round 1, A-R1-002).
@pytest.mark.parametrize(
    "command",
    [
        '{ "$a" "$b"; }',
        'for f in a b; do "$cmd" "$f"; done',
        'if true; then "$EDITOR" "$file"; fi',
    ],
)
def test_issue_325_unknown_words_after_a_reserved_word_stay_no_match(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)
    assert not evaluate_gate(tmp_path, command).block


# A role word of unknown value after a reserved word still pairs with a literal
# one, also behind an option whose value is unknown.
@pytest.mark.parametrize(
    "command",
    [
        'for p in create; do pr "$p" --base master; done',
        'for f in a; do pr -R"$r" "$y" --base master; done',
    ],
)
def test_issue_325_role_word_after_a_reserved_word_with_a_literal_partner_is_refused(
    command, tmp_path
):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "DYNAMIC_PR_ARGUMENT",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block


def test_issue_325_shell_script_with_unknown_role_words_is_refused(tmp_path):
    command = "bash -c 'gh \"$1\" \"$2\" --base master' _ pr create"
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
    assert evaluate_gate(tmp_path, command).block


# A role word of unknown value needs a role partner in the slot gh reads next:
# with $x as pr, view holds the create slot, and --repo= keeps its own value.
@pytest.mark.parametrize(
    "command",
    [
        'gh --repo="$r" pr view 12',
        'gh -R"$r" issue list',
        'gh -R "$r" pr list',
        'gh pr view "$n"',
        'gh api "repos/$r/pulls"',
        'gh -R"$r" pr view "$n"',
        'gh pr --repo="$r" view "$n"',
        'gh "$x" view "$n"',
        'gh --repo="$r" run view "$id" --log',
    ],
)
def test_issue_325_gh_without_a_role_pair_stays_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)


# After a reserved word an alias may end with gh, but a lone `[` stays `[` and
# cannot be an option, so the words after it are not read as gh's slots.
@pytest.mark.parametrize(
    "command",
    [
        'while [ "$(date +%s)" -lt "$end" ]; do sleep 15; done',
        'until [ "$a" -ge "$b" ]; do sleep 1; done',
    ],
)
def test_issue_325_test_bracket_after_a_reserved_word_stays_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)


# Issue #325: code passed to an executable of unknown value that names gh as a
# word is read even when an expansion is part of it; the expansion stays one.
@pytest.mark.parametrize(
    "command",
    [
        '"$SHELL" -c "gh pr create --base $b"',
        '"$a" "gh pr create --base $b"',
        '"$a" -c "gh pr create --base $b --title t"',
        # eval joins its arguments, so a candidate split across them is one.
        '"$a" "x=$v; gh pr" create --base master',
    ],
)
def test_issue_325_unknown_executable_with_a_candidate_script_holding_an_expansion_is_refused(
    command, tmp_path
):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "UNKNOWN_LAUNCHER",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


# The text of an argument with an expansion is read in addition to the joined
# reading that keeps it one unknown word, never in its place: its own syntax may
# comment out or quote the words after it, while eval reads the expanded value,
# where a backslash from $b or the substitution escapes the blank before `#`
# (review-fix round 1, A-R1-001). The last three were refused before as well.
@pytest.mark.parametrize(
    "command",
    [
        r"""a=eval; "$a" "x=$(printf '\\') #gh" gh 'pr create'""",
        '"$a" "x=$b #gh" gh \'pr create\'',
        '"$a" "x=$b #gh" "gh pr" create',
        '"$a" "x=$b \'gh" gh \'pr create\'',
        '"$a" "x=$b \\"gh" gh \'pr create\'',
        '"$a" "x=$b <<gh" gh \'pr create\'',
    ],
)
def test_issue_325_expansion_text_does_not_replace_the_unknown_word_in_joined_code(
    command, tmp_path
):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert (result.kind, result.reason) == (
            ScanKind.AMBIGUOUS_CANDIDATE,
            "UNKNOWN_LAUNCHER",
        ), (base, result)
    assert evaluate_gate(tmp_path, command).block
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


@pytest.mark.parametrize(
    "command",
    [
        '"$SHELL" -c "echo $b"',
        "bash -c 'echo \"$1\" \"$2\"' _ a b",
        "trap 'rm -f \"$tmp\"' EXIT",
        '"$VENV/bin/python" -m pytest -k \'a or b\' tests',
        "\"$BX\" run 'for f in /var/log/*; do ls -l $f; done'",
        '"$BX" run "ls -l $f; cat $g"',
        '"$a" "$x gh-pages"',
    ],
)
def test_issue_325_unknown_executable_scripts_without_gh_stay_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.NO_MATCH, "PARSE_ERROR")


# Code that names gh but holds no candidate is read and allowed, as the same
# command written directly is; an unquoted expansion in it is refused there
# too. The hint, which reads any literal gh as a candidate, is not asked.
@pytest.mark.parametrize(
    "command",
    [
        '"$a" "gh pr view \\"$n\\""',
        '"$SHELL" -c "gh api \\"repos/$r/pulls\\" --jq .number"',
    ],
)
def test_issue_325_unknown_executable_scripts_naming_gh_without_a_candidate_stay_no_match(
    command,
):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)


# Issue #340: a program of unknown value may read code out of an argument in a
# form of its own, as env does with `-S`, script with `-c` and git with an alias.
@pytest.mark.parametrize("program", ['"$E"', "$E"], ids=["quoted", "unquoted"])
@pytest.mark.parametrize(
    "arguments",
    [
        "'-Sgh pr create'",
        "'--split-string=gh pr create'",
        "'--split=gh pr create'",
        "'-iSgh pr create'",
        "-i '-Sgh pr create'",
        "'-Sgh  pr  new'",
        "'-Sgh -R a/b pr create'",
        "'-Sgh pr' create",
        "\"-Sbash -c 'gh pr create'\"",
        "'-qcgh pr create' /dev/null",
        "-q '--command=gh pr create' /dev/null",
        "-q '-csh \\\n-c \"gh pr create\"' /dev/null",
        "-c 'alias.x=!gh pr create' x",
        "-c alias.x='!gh pr create' x",
        # env -S and a shell drop quotes and backslashes from the word.
        "'-Sg\"h\" pr create'",
        "\"-S'gh' pr create\"",
        "'-Sgh \"pr\" cr\"eat\"e'",
        r"'-Sgh\_pr\_create'",
        r"-q '-cg\h pr create' /dev/null",
        "-c 'alias.x=!g\"\"h pr create' x",
        # A value the gate cannot know may be the rest of the command.
        '"-Sgh pr $X"',
        '"-Sgh $X create"',
        '"-Sgh$X"',
        "'-Sgh ${P} create'",
        '-Sgh pr "$X"',
        '-Sgh "$X" create',
        '-Sgh "$X" "$Y"',
        '--split-string=gh pr "$X"',
        # The option itself may be the unknown value.
        "\"$P\"'gh pr create'",
        "-\"$P\"'gh pr create'",
        "\"$P\"'-Sgh pr create'",
        "-c \"alias.x=$B\"'gh pr create' x",
        # env reads options out of the split code again, and code for a shell or
        # an editor may hold such a word itself.
        "'-S-Sgh pr create'",
        "'-S-S-iSgh pr create'",
        "'-S -Sgh pr create'",
        "'--split-string=-Sgh pr create'",
        "'-Senv -Sgh pr create'",
        "-c \"env '-Sgh pr create'\"",
        "\"env -i '-Sgh pr create'\"",
        "-c \"alias.x=!env '-Sgh pr create'\" x",
        "-c 'alias.x=! g\"\"h pr create' x",
        "-es '+!gh pr create' +q",
        "-es -c ':!gh pr create' -c q",
        # The word is not read as code, so a gh read in it is refused as well.
        "log --grep='gh api'",
        # env -S and `$'...'` decode an escape to a blank or a line break.
        r"""'-Ssh -c "gh\tpr\tcreate"'""",
        r"""'-Ssh -c "\tgh pr create"'""",
        r"""'-Ssh -c "true;\ngh pr create"'""",
        r"""-S 'sh -c "gh\tpr\tcreate"'""",
        r"""-S 'sh -c "\x20gh\x20pr\x20create"'""",
        # gh may stand behind a path or another program in the code.
        "-c \"alias.x=!env '-S/usr/bin/gh pr create'\" x",
        "-c 'alias.x=!sh -c \"gh pr create\"' x",
        "-c 'alias.x=!env gh' x pr create",
        "-es '+r!sh -c \"gh pr create\"' +q",
        "-c core.fsmonitor='sh -c \"gh pr create\"' status",
        "-o 'ProxyCommand sh -c \"gh pr create\"' host",
        "--eval 'x:;@gh pr create' x",
        "-e 'system(\"gh pr create\")'",
        "-e 'exec \"gh\",\"pr\",\"new\"'",
        "ls-remote 'ext::sh -c \"gh% pr% create\"'",
        # The end of an expansion's name is kept, so the gh after it is seen.
        '"-S$X"gh "$Y" "$Z"',
        '"-S${X}"gh "$Y" "$Z"',
        '"-S$1"gh "$Y" "$Z"',
        '"$P"gh "$Y" "$Z"',
    ],
)
def test_issue_340_gh_glued_to_an_option_of_an_unknown_executable_is_refused(
    program, arguments, tmp_path
):
    command = f"E=env; {program} {arguments}"
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
        if program == '"$E"':
            assert result.reason == "UNKNOWN_LAUNCHER", (base, result)
    assert evaluate_gate(tmp_path, command).block
    hinted = scan_pr_create(command + "\necho x)", expected_base="master")
    assert (hinted.kind, hinted.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


@pytest.mark.parametrize(
    "command",
    [
        "\"$G\" log --grep 'gh api'",
        "git log --grep='gh api'",
        '"$G" log --grep=\'pr create\'',
        # A longer word that only ends in or starts with gh is not gh.
        '"$T" --effort=high run task',
        '"$T" --effort=xhigh "$x" "$y"',
        '"$T" --note=\'high priority\' a b',
        "\"$T\" '--note=rough pr' create",
        '"$T" "$high" "${weigh}" "level=$high"',
        '"$T" --level=mid-high "a-high pr" create',
        '"$T" "${TOOL:-gh}"',
        '"$G" push --branch=gh-pages origin main',
        '"$T" deploy-gh "a deploy-gh job"',
        '"$T" --env=gh_token --file=gh.txt a b',
        '"$T" key=high mode=gh-pages a',
        # The name of an expansion is not gh, whatever follows it.
        '"$T" plot.py "$high:$low" "$high/file.txt" "$weigh priority"',
        '"$T" "$dir"ghost "${dir}gh-pages" "${high}/file.txt"',
        # `[` and `[[` do not run their arguments.
        '[ "$opt" = "--tool=gh" ]',
        '[[ "$opt" == "--tool=gh" ]]',
        '[ "$opt" = -gh ]',
        # A dash that starts no option, and words that do not create a PR.
        '"$T" --body "- gh auth status first"',
        "\"$T\" -c 'print(-high, x[-high])'",
        "\"$T\" -c 'x = -high'",
        "\"$T\" -c 'print(low, -high, a * -rough + -weigh)'",
        '"$T" --body "gh project list shows new items"',
        '"$T" --title "gh notes" -f title="gh notes"',
        # A read allowed since #312.
        "B=/x/build; ls $B/sources",
    ],
)
def test_issue_340_arguments_that_do_not_name_gh_as_code_stay_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)


# gh stands in the argument, but the place of `pr` or `create` holds a value the
# scanner cannot know: whatever stands before gh, the program may run it.
@pytest.mark.parametrize(
    "before", ["", "x ", "ProxyCommand=", "a = ", "x:;@", "K=/usr/bin/", "system("]
)
@pytest.mark.parametrize(
    "code",
    [
        "gh pr $X",
        "gh pr '$X'",
        "gh pr '${X}'",
        "gh '$X' create",
        "gh '$X' '$Y'",
        "gh '$X'",
        "gh pr c'$X'",
        "gh p'$X' create",
        "gh pr $(echo create)",
        "gh $(echo pr) create",
        "gh pr `echo create`",
        "gh -R o/r pr '$X'",
        "gh -R '$R' '$X' create",
        "gh pr --repo o/r '$X'",
        "gh pr --base m '$X'",
        "gh --a --b --c --d --e --f --g --h --i pr '$X'",
        "gh view; gh pr '$X'",
    ],
)
def test_issue_340_an_unknown_value_in_the_place_of_pr_or_create_is_refused(
    before, code, tmp_path
):
    command = f'"$S" -o "{before}{code}" host'
    for text in (command, command + "\necho x)"):
        for base in (None, "master"):
            result = scan_pr_create(text, expected_base=base)
            assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, text, result)
    assert evaluate_gate(tmp_path, command).block


# eval joins its arguments, so the unknown value may stand in the next one.
@pytest.mark.parametrize(
    "arguments",
    [
        'gh "$X"',
        "gh \"pr '$X'\"",
        'gh "pr $(echo create)"',
        'gh -R o/r "$X"',
        '-- gh "$X"',
        '/usr/bin/gh "$X"',
    ],
)
def test_issue_340_an_unknown_value_after_gh_in_joined_arguments_is_refused(arguments):
    for text in (f'"$T" {arguments}', f'"$T" {arguments}\necho x)'):
        result = scan_pr_create(text, expected_base="master")
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (text, result)


@pytest.mark.parametrize(
    "command",
    [
        # The unknown value stands after a command that creates no PR.
        "\"$S\" host \"cd /x; gh pr view '$N'\"",
        "\"$S\" host \"gh pr checks '$N' --repo '$R'\"",
        "\"$S\" host \"gh -R '$R' issue list\"",
        "\"$S\" host \"gh --repo '$R' pr view '$N'\"",
        "\"$S\" host \"gh issue view '$N'; pr '$X'\"",
        "\"$S\" host \"gh api '$U'\"",
        '"$S" gh api "$U"',
        '"$S" gh pr view "$N"',
        '"$S" gh -R "$R" issue list',
        # eval would not run this gh: it is an argument of another command.
        '"$S" which gh "$D"',
        '"$S" --tool gh --dir "$D"',
        '"$S" "installed gh" "$D"',
        '"$S" "$(date) a" "b `date`"',
        # The name is known, so its arguments are not code.
        "ssh -o \"ProxyCommand=gh pr '$X'\" host",
    ],
)
def test_issue_340_an_unknown_value_elsewhere_after_gh_stays_no_match(command):
    result = scan_pr_create(command, expected_base="master")
    assert result.kind is ScanKind.NO_MATCH, result


# Issue #345: where the value of an option ends is unknown once a program reads the
# code its own way, so the value may hide the place of `pr` or `create`.
@pytest.mark.parametrize("before", ['-S "', '-o "ProxyCommand=', 'host "cd /x; '])
@pytest.mark.parametrize(
    "code",
    [
        # A value of several words, one that looks like an option, and one that is
        # `pr` itself.
        "gh pr -t 'a b' '$X'",
        "gh -R 'a b' pr '$X'",
        "gh pr -b -R '$X'",
        "gh -t pr pr '$X'",
        "gh -t 'a b' '$P' create",
        "gh pr -t 'a b' -b 'c d' '$X'",
        "gh pr -d --title 'a b' '$X'",
        "gh pr -- a '$X'",
        "gh pr -t a\\\\ b '$X'",
        "gh -t 'gh issue' pr '$X'",
        "'gh', 'pr', '-t', 'a b', '$X'",
        # The value of -R is one word, unless a substitution holds a blank.
        "gh -R '$(echo o/r)' pr '$X'",
        "gh -R \\\"\\$(echo o/r)\\\" pr '$X'",
        "gh -R \\\"\\${R:-o/r }\\\" pr '$X'",
        "gh -R -R pr -t 'a b' '$X'",
        # A word of symbols alone, such as a line continuation or an empty string,
        # takes no place.
        "gh pr \\\\\n '$X'",
        "gh \\\\\n pr '$X'",
        "gh \\\\\n '$P' create",
        "gh -R o/r \\\\\n pr '$X'",
        "gh -R \\\\\n o/r pr '$X'",
        "gh \\\\\n -R o/r \\\\\n -R o/r pr \\\\\n \\\\\n '$X'",
        "gh pr '' '$X'",
        "gh -R '' pr '$X'",
        "system(\\\"gh pr \\\" \\\"$X\\\")",
        "'gh pr ' + '$X'",
        "'gh ' . 'pr ' . '$X'",
        "gh pr ^\n '$X'",
        # A line continuation inside an option leaves its dash alone in a word.
        "gh pr -\\\\\nt 'a b' '$X'",
        "gh pr --\\\\\ntitle 'a b' '$X'",
        "gh -\\\\\nt 'a b' '$P' create",
        # With $R empty, -R takes o/r as its value.
        "gh -R'$R' o/r pr '$X'",
        "gh pr -R'$R' o/r '$X'",
        "gh pr -R'$R' o/r -t 'a b' '$X'",
        "gh pr -R\\\"\\$R\\\" o/r -t 'a b' '$X'",
        # A word after an option may be its value, or one that gh never sees.
        "gh pr -Ro/r 2>&1 '$X'",
        "gh --repo=o/r 2>/dev/null pr '$X'",
        "gh --repo='$R' 2>&1 '$P' create",
    ],
)
def test_issue_345_an_unknown_value_behind_an_option_of_gh_is_refused(
    before, code, tmp_path
):
    command = f'"$E" {before}{code}"'
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
    assert evaluate_gate(tmp_path, command).block


# eval and ssh join their arguments, so gh need not start the first one.
@pytest.mark.parametrize(
    "arguments",
    [
        "\"cd /; gh\" \"pr '$X'\"",
        "\"cd /x && /usr/bin/gh\" \"pr '$X'\"",
        "\"cd /x; gh pr\" \"-t 'a b' '$X'\"",
        '"cd /x; gh" "$X"',
        "\"cd /x\ngh\" \"'$P' '$X'\"",
        "host gh \"pr '$X'\"",
        "host gh \"'$P' create\"",
        "host gh \"-t 'a b' pr\" \"'$X'\"",
        "gh \"-t 'a b' pr '$X'\"",
        # `pr create` may stand there as it is, with the unknown value elsewhere.
        "gh \"pr create '$X'\"",
        "gh \"pr -R=o/r create '$X'\"",
        "gh \"pr --repo '$R' create\"",
        "\"cd /; gh\" \"--repo '$R' pr new\"",
        "\"cd /; gh\" \"-R '$R' pr -t 'a b' create\"",
        "\"cd /; gh\" \"-R '$R' -t 'a b' pr create\"",
        "gh \"pr \\\\\n '$X'\"",
        "\"cd /; gh\" \"\\\\\n pr '$X'\"",
        "gh \"pr \\\\\n create '$X'\"",
        "gh \"-R '' pr create '$X'\"",
        "gh \"-R o/r '' pr '' create '$X'\"",
        "gh pr + \"$X\"",
        "gh \"-R'$R' o/r pr '$X'\"",
        "gh \"pr --repo=o/r 2>&1 '$X'\"",
    ],
)
def test_issue_345_a_gh_command_split_between_arguments_is_refused(arguments, tmp_path):
    command = f'"$E" {arguments}'
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
    assert evaluate_gate(tmp_path, command).block


@pytest.mark.parametrize(
    "command",
    [
        "\"$S\" host \"gh -R '$R' issue list\"",
        "\"$S\" host \"gh -R '${R}' issue list --search 'a b' --jq '$Q'\"",
        "\"$S\" host 'gh -R \"${R}\" issue list; echo \"$X\"'",
        "\"$S\" host \"gh -Ro/r pr view '$N'\"",
        "\"$S\" host \"gh --repo='$R' pr view '$N'\"",
        "\"$S\" host \"gh -R o/r issue list; echo '$X'\"",
        "\"$S\" host \"gh pr view -t 'a b' '$N'\"",
        "\"$S\" host \"gh pr list --search 'a b' --json number\"",
        "\"$S\" host \"gh pr -t 'a b' view 3\"",
        "\"$S\" host \"gh issue list \\\\\n --search '$X'\"",
        "\"$S\" host \"gh \\\\\n issue list '$X'\"",
        "\"$S\" host \"gh -R o/r \\\\\n pr \\\\\n view '$N' \\\\\n --json title\"",
        "\"$S\" -c \"which gh && echo '$X'\"",
        '"$S" "cd /x; gh issue" view "$N"',
        '"$S" gh pr list --search "$Q" --label new',
        '"$S" gh pr view "$N" --json create',
        # Only a word that a PR command needs makes this gh more than a word.
        '"$S" install gh "$D" --quiet',
        '"$S" --tool gh "--dir=$D"',
    ],
)
def test_issue_345_reads_and_words_after_gh_stay_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)


# Every gh here starts a run of -R options that reaches the end of the text, so
# reading each run anew takes minutes near the size limit.
def test_issue_345_a_long_run_of_repository_options_is_read_once():
    command = f"\"$S\" host \"gh {'-R gh ' * 40000}view '$X'\""
    started = time.perf_counter()
    scan_pr_create(command, expected_base="master")
    elapsed = time.perf_counter() - started
    assert elapsed < 5.0, elapsed


# No flag of gh and no `;` ends its command here, though gh prints and creates
# nothing after --version. The flag may be the value of an option, also of one in
# an earlier argument, and a `;` may be part of a word: env does not split there.
@pytest.mark.parametrize(
    "code",
    [
        "gh pr -t --help '$X'",
        "gh pr --title --version '$X'",
        "gh -R -h pr '$X'",
        "gh --help=false pr '$X'",
        "gh --help$Y pr '$X'",
        "gh --version=false pr '$X'",
        "gh --help;$Y pr '$X'",
        "gh --version; gh pr '$X'",
        "gh --help;gh pr '$X'",
        "gh pr --body a; $X",
        "gh pr --title=a; $X",
        "gh pr --body 'a;b' $X",
        "gh pr -t 'a': '$X'",
        # A flag inside an option's value of several words, however it is quoted.
        "gh pr -t 'a -h' '$X'",
        "gh pr --body 'see --version' '$X'",
        "gh pr --title 'Fix --help; output' '$X' --base master",
        "gh pr -t a\\ --version '$X'",
        "gh -R 'o/r --version' pr '$X'",
        "gh pr -t 'use gh --version' '$X'",
        "gh pr -t 'use gh -h; then' '$X'",
        "gh pr -t 'a deploy-gh' '$X'",
        # A later word takes --help back, also behind a redirection.
        "gh --help --help=false pr '$X'",
        "gh pr --help -R o/r --help=false '$X'",
        "gh pr --help '$Y' '$X'",
        "gh -h --help=false pr '$X'",
        "gh --help&>/dev/null --help=false pr '$X'",
        "gh pr --help&>>/dev/null --help=false '$X'",
        # These create no PR.
        "gh --help; echo '$X'",
        "gh pr -h|grep '$X'",
        "gh --version; echo '$X'",
        "cd /x && gh pr --version '$X'",
    ],
)
def test_issue_340_an_unknown_value_after_a_flag_of_gh_is_refused(code, tmp_path):
    command = f'"$E" -S "{code}"'
    for text in (command, command + "\necho x)"):
        result = scan_pr_create(text, expected_base="master")
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (text, result)
    assert evaluate_gate(tmp_path, command).block


# A `-` before gh may belong to no name: make drops it, perl, ruby and sed take it
# as a delimiter, and a shell reads the default of an unset variable after it. So
# another command whose name ends in -gh is refused as well.
@pytest.mark.parametrize(
    "code",
    [
        "x:;-gh pr $X",
        "-gh pr $X",
        "exec qw-gh pr $X-",
        "%x-gh pr $X-",
        "s-foo-gh pr $X-e",
        "1s-foo-gh pr $X-e",
        "100s-foo-gh $X",
        "/f/s-foo-gh $X",
        "/f/IMs-foo-gh $X",
        "\\${deploy-gh pr $X}",
        "$Y-gh pr $X",
        "gh pr -t deploy-gh $X",
        "deploy-gh '$X'",
        "cd /x; /opt/bin/deploy-gh --env '$X'",
        # The delimiter opened before the word that looks like a name.
        "s-/foo-gh pr $X-e",
        "s-.*/foo-gh pr $X-e",
        "s-x foo-gh pr $X-e",
        "s-x; foo-gh pr $X-e",
        "/x/s-x /foo-gh pr $X-e",
        "s -x foo-gh pr $X-e",
        "$Y foo-gh pr $X-e",
    ],
)
def test_issue_340_a_dash_before_gh_is_refused(code, tmp_path):
    command = f'"$E" -e "{code}"'
    for text in (command, command + "\necho x)"):
        result = scan_pr_create(text, expected_base="master")
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (text, result)
    assert evaluate_gate(tmp_path, command).block


@pytest.mark.parametrize(
    "command",
    [
        # eval joins its arguments, so the delimiter may stand in an earlier one.
        """"$E" "echo 'x foo' | sed 's-x" "foo-gh pr $X-e'\"""",
        # A later command of the script shortens the name to gh.
        """"$S" -c "echo x | sed 's/x/deploy-gh pr $X/;s/deploy-//e'\"""",
        # The option whose value names gh stands in an earlier argument.
        """"$E" "{ gh -t" "'use gh --version;' pr '$X'; }\"""",
    ],
)
def test_issue_340_gh_that_its_own_argument_does_not_show_is_refused(command, tmp_path):
    for text in (command, command + "\necho x)"):
        result = scan_pr_create(text, expected_base="master")
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (text, result)
    assert evaluate_gate(tmp_path, command).block


# A program may take gh's words as the strings of a list.
@pytest.mark.parametrize(
    "code",
    [
        "exec 'gh','pr','$X'",
        "exec 'gh', 'pr', '$X'",
        "exec 'gh','$X','create'",
        "exec 'gh','$X'",
        "exec '/usr/bin/gh','-R','o/r','pr','$X'",
        'exec \\"gh\\",\\"pr\\",\\"$X\\"',
        "subprocess.run(['gh', 'pr', '$X'])",
        "os.execvp('gh', ('gh', 'pr', '$X'))",
        "spawnSync('gh', ['pr', '$X'])",
        "run(['gh'\n, 'pr'\n, '$X'])",
        "run({'argv': ['gh', 'pr', '$X']})",
        # This one creates no PR.
        "run(['gh', '--version'], '$X')",
    ],
)
def test_issue_340_an_unknown_value_in_a_list_after_gh_is_refused(code, tmp_path):
    command = f'"$P" -e "{code}"'
    for text in (command, command + "\necho x)"):
        for base in (None, "master"):
            result = scan_pr_create(text, expected_base=base)
            assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, text, result)
    assert evaluate_gate(tmp_path, command).block


@pytest.mark.parametrize(
    "code",
    [
        "run(['gh', 'pr', 'view', '$X'])",
        "run(['gh', 'api', '$X'])",
        "print('gh', 'is', '$X')",
        "tool(name='gh', value='$X')",
        "with 'tool':'gh','name':'$X'",
        "with 'tool': 'gh', 'name' : '$X'",
        "with 'tool' => 'gh', 'name' => '$X'",
        "it uses git, gh, '$X'",
        "see /x/gh/pr/'$X'",
    ],
)
def test_issue_340_a_list_that_creates_no_pr_stays_no_match(code):
    for text in (f'"$P" -c "{code}"', f'"$P" -c "{code}"\necho x)'):
        result = scan_pr_create(text, expected_base="master")
        assert result.kind is ScanKind.NO_MATCH, (text, result)


# Names that only begin like a variable that chooses a program.
@pytest.mark.parametrize(
    "command",
    [
        "B=/x/build; cat $B/MANIFEST.in",
        "B=/x/build; grep -n GITHUB_TOKEN $B/ci.yml",
        "B=/x/build; grep -n GITLAB_REPO $B/ci.yml",
        "B=/x/build; grep -n GHCR_USER $B/ci.yml",
        "B=/x/build; cat $B/LESSONS.md",
        "B=/x/build; grep -n MANAGED_BY $B/x",
        "B=/x/build; cat $B/MANUAL.md",
        "B=/x/build; grep -n MANDATORY $B/x",
    ],
)
def test_issue_340_a_name_that_only_begins_like_a_program_variable_stays_no_match(command):
    result = scan_pr_create(command, expected_base="master")
    assert result.kind is ScanKind.NO_MATCH, result


@pytest.mark.parametrize(
    "name",
    ["GIT_PAGER", "GIT_SSH_COMMAND", "GIT_CONFIG_COUNT", "GH_PAGER", "GH_CONFIG_DIR"]
    + ["LESS", "LESSOPEN", "LESSEDIT", "MANOPT", "MANPAGER", "MANPATH", "MANROFFOPT"]
    + ["MAN_KEEP_STDERR", "PATH", "PAGER", "EDITOR"],
)
def test_issue_340_a_program_variable_still_settles_no_reference(name):
    result = scan_pr_create(f"B=/x/build; grep -n {name} $B/x", expected_base="master")
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, result


# The same rule in the hint, which judges a command the parser cannot read.
@pytest.mark.parametrize(
    "command",
    [
        '"$T" --effort=high "$high/file.txt" "${TOOL:-gh}"',
        "\"$T\" -c 'print(-high, x[-high])'",
        "\"$T\" -c 'x = -high'",
        '[ "$opt" = "--tool=gh" ]',
        '[[ "$opt" == "--tool=gh" ]]',
        'if [ "$opt" = "--tool=gh" ]; then echo a; fi',
    ],
)
def test_issue_340_the_hint_keeps_names_and_test_commands_out(command):
    result = scan_pr_create(command + "\necho x)", expected_base="master")
    assert result.kind is ScanKind.NO_MATCH, result


@pytest.mark.parametrize("separator", ["\n", "; ", " && ", " | "])
def test_issue_340_a_test_command_does_not_cover_the_next_command(separator):
    command = f"""[ "$opt" = x ]{separator}"$E" '-Sgh pr create'"""
    for text in (command, command + "\necho x)"):
        result = scan_pr_create(text, expected_base="master")
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (text, result)


@pytest.mark.parametrize(
    "command",
    [
        r"""env '-Ssh -c "gh\tpr\tcreate"'""",
        r"""env -S 'sh -c "gh\tpr\tcreate"'""",
        r"""env -S 'sh -c ":\ngh pr create"'""",
        r"""env -S 'sh -c "# x\ngh pr create"'""",
        r"""env -S 'sh -c gh\tpr\tcreate'""",
        r"""env --split-string='sh -c "gh\tpr\tcreate"'""",
    ],
)
def test_issue_340_env_split_string_escapes_separate_the_words_of_its_code(
    command, tmp_path
):
    for text in (command, command + "\necho x)"):
        result = scan_pr_create(text, expected_base="master")
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (text, result)
        assert evaluate_gate(tmp_path, text).block


@pytest.mark.parametrize(
    "command",
    [
        r"""env -S 'printf "a\tb\n"'""",
        r"""env -S 'sh -c "echo a\techo b"'""",
        # env keeps an escape in single quotes, and sh reads ghtprtcreate.
        r"""env -S "sh -c 'gh\tpr\tcreate'" """,
    ],
)
def test_issue_340_env_split_string_escapes_without_a_candidate_stay_no_match(command):
    assert scan_pr_create(command, expected_base="master").kind is ScanKind.NO_MATCH


# The scanner does not parse the temporary block's array assignment or `((`
# loop, and the hint cannot rule out a candidate: its last line alone passes
# "${temporary_start_args[@]}", any number of words of unknown value, to a
# command the gate does not model. The skill has to run it as a script file.
def test_task_temporary_start_block_stays_refused():
    result = scan_pr_create(_TASK_TEMPORARY_START_BLOCK, expected_base="master")
    assert (result.kind, result.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")
    last_line = _TASK_TEMPORARY_START_BLOCK.splitlines()[-1]
    assert last_line.endswith('"${temporary_start_args[@]}"')
    result = scan_pr_create(last_line, expected_base="master")
    assert (result.kind, result.reason) == (ScanKind.AMBIGUOUS_CANDIDATE, "DYNAMIC_PR_ARGUMENT")


@pytest.mark.parametrize(
    "command",
    [
        "rtk gh pr list --label new",
        "grep -n gh README.md",
        'grep -n "$PAT" "docs/*.md" "skills/*/SKILL.md"',
        'rg "$Q" "src/*.rs" "tests/*.rs"',
        'cat "$D/a*" "$D/b*" "$D/c*"',
        'cat "$(ls)" "$(ls)" "$(ls)"',
        'cat "*"',
        'ls -la "*"',
        'du -sh "*"',
        'ls "*.c" "*.h" "*.txt"',
    ],
)
def test_ordinary_expansion_commands_stay_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)


# Bash turns a brace word into several words before the command runs, and an
# alternative can then land in any role, an option value or a script. Modeling
# that kept missing forms, so any brace word outside a data command is refused.
@pytest.mark.parametrize(
    "command",
    [
        "eval gh {'pr create',--fill}",
        'gh $""{pr,create} --base master',
        "pxz=pr; gh $p{x,y}z create",
        "bash -o {posix,-c} 'gh pr create'",
        "bash --rcfile {/dev/null,-c} 'gh pr create'",
        "{gh,} pr create --base master",
        "rtk {gh,} pr create --base master",
        "gh pr create --base master --title {t,--head=x}",
        "gh pr create --base {master,x}",
        "nice -n {5,gh} pr create",
        "bash -c 'gh {pr,create}'",
        "eval gh {'pr create',--fill} echo",
        "${x}{gh,pr,create} --fill",
        "exec {gh,pr,create} --fill",
        "command {gh,pr,create} --fill",
        "time {gh,pr,create} --fill",
    ],
)
def test_brace_words_are_refused_without_analysis(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
        assert result.reason == "BRACE_EXPANSION", (base, result)


@pytest.mark.parametrize(
    "command",
    [
        'bash -c "{gh,} pr create --base master $x"',
        'bash -c "gh {pr,create} --base master $x"',
        "bash -c $'{gh,} pr\\x20create --base master'",
        "f() { {gh,} pr create --base master; }; f",
        "a=(1); {gh,} pr create --base master",
        "a=(1); {gh,pr,create}",
        "cat <({gh,} pr create)",
        "eval '{gh,pr} create'",
        "sh -c \"eval 'gh {pr,create}'\"",
        'bash -c "nice {gh,} pr create --base master $x"',
        pytest.param(
            "true; " * (MAX_TOKENS // 2 + 1) + "{gh,} pr create --base master",
            id="token-limit-brace-gh",
        ),
        pytest.param(
            "#" + "x" * MAX_COMMAND_BYTES + "\n{gh,} pr create --base master",
            id="command-limit-brace-gh",
        ),
    ],
)
def test_brace_words_in_unparsed_or_dynamic_scripts_are_ambiguous(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# A brace group that holds any of these stays ambiguous. The parser refuses a
# `${...}` or `$[...]` that holds a blank or a shell operator outside quotes,
# and it still ends a word inside `$(case ...)` or a process substitution, so
# such a group is refused or reaches the scanner in pieces that are not brace
# words.
_WORD_CUTS = [
    "${x# }",
    "${x#\t}",
    "${x#\n}",
    "${x#;}",
    "${x#|}",
    "${x#&}",
    "${x#<}",
    "${x#>}",
    "${x#)}",
    "${x#(}",
    "$[ 0 ]",
    "$(case x in x) ;; esac)",
    "<(:)",
    ">(:)",
]


@pytest.mark.parametrize("cut", _WORD_CUTS)
@pytest.mark.parametrize(
    "template", ["{gh,pr,create,--fill%s}", "gh {pr%s,create} --fill"]
)
def test_brace_groups_cut_into_pieces_stay_ambiguous(template, cut):
    command = template % cut
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# A `}` closes the parameter expansion before the brace group around it, so
# the `;` after `${x}` still ends the command and `gh pr create` runs. The
# function definition sends the second one to the hint judge.
@pytest.mark.parametrize(
    "command",
    [
        "echo {a${x}; gh pr create --fill; echo }",
        "f() { :; }; echo {a${x}; gh pr create --fill; echo }",
    ],
)
def test_brace_group_around_a_closed_parameter_stays_ambiguous(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# `${` opens a parameter expansion only when the `$` is right before the
# brace; after an empty quote the brace opens a group, so the `;` after it still
# ends the command. The function definition sends the second one to the hint judge.
@pytest.mark.parametrize(
    "command",
    [
        'echo $""{x; gh pr create --fill; echo }',
        'f() { :; }; echo $""{x; gh pr create --fill; echo }',
    ],
)
def test_brace_group_after_an_empty_quote_is_ambiguous(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# Simple parameter and arithmetic regions stay within the lexical word.
# Quoting protects lexical boundaries around shell metacharacters.
@pytest.mark.parametrize(
    "command",
    [
        'first="${sh%% *}"; echo "$first"',
        'b="${spec%% *}"; want="${spec#* }"',
        'ls "${dir:-/tmp}" | head',
        'echo "${x:-}}"',
        'echo "${HOME}/x"; echo "${#arr[@]}"; echo "${arr[*]}"; '
        'echo "${x//a/b}"; echo "${x:-$HOME}"',
        'echo "$[1+2]" "$[ 1 + 2 ]"',
        'echo "${x:-a b; c|d}"',
        "echo '$${x}'",
        'echo "${x[0]}" "${a[i+1]}"',
    ],
)
def test_simple_parameter_and_bracket_expansions_are_no_match(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.NO_MATCH, (base, result)


# The cost of refusing an expansion the parser does not model: these cannot
# create a PR but are refused. Quoting the expansion avoids the refusal, and
# so does moving a pattern that holds a blank into a variable:
# `p=' *'; first=${sh%%$p}`. The function definitions send their commands to
# the hint judge, which refuses them too.
@pytest.mark.parametrize(
    "command",
    [
        "first=${sh%% *}; echo $first",
        "b=${spec%% *}; want=${spec#* }",
        "FSTAT=${META%% *}; FSHA=${META#* }",
        "a=${pair% *}; c=${pair#* }",
        "f() { u=${u%% *}; echo $u; }; f",
        "x=${y:-a b} make",
        "echo $[ 1 + 2 ]",
        "echo ${p%%|*}",
        'echo "${c#"$MAIN"}"',
        "echo ${x",
        "echo ${x/[}a]/y}",
        "f() { :; }; echo ${x:-;} gh pr create --fill",
        "f() { :; }; echo $[ x | 1 ] gh pr create --fill",
    ],
)
def test_unmodeled_expansions_without_a_pr_command_are_refused(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# A blank inside `${...}` refuses the first three before the brace check. With
# a simple expansion the word is one brace word, refused although it is read as
# an option value.
@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("gh -R {o/r,pr,create${x# -R }}", "UNMODELED_EXPANSION"),
        ("gh -R {o/r,pr,create${x# -R }} --fill", "UNMODELED_EXPANSION"),
        ("gh --repo {o/r,pr,create${x# --repo }}", "UNMODELED_EXPANSION"),
        ("gh -R {o/r,pr,create${x}} --fill", "BRACE_EXPANSION"),
    ],
)
def test_brace_pieces_read_as_option_values_are_refused(command, reason):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
        assert result.reason == reason, (base, result)


# A word left with an unclosed brace group refuses the command when its words
# could form `pr create`. bash keeps such a brace literal, so this refusal is
# false; the check stays for parser cuts that are not known yet.
def test_unclosed_brace_group_refuses_a_reachable_pr_create():
    for base in (None, "master"):
        result = scan_pr_create("gh -R {o/r,pr,create --fill", expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
        assert result.reason == "BRACE_EXPANSION", (base, result)


# bash keeps `${...}` and `$[...]` in one word whatever they hold. A blank,
# `;`, `|` or newline inside them outside quotes refuses the command, so the
# pieces never reach the scanner. The function definition sends the last one
# to the hint judge.
@pytest.mark.parametrize(
    "command",
    [
        "gh p${x# }r create --fill",
        "gh pr c${x# }reate --fill",
        "g${x# }h pr create --fill",
        "gh p${x#;}r create --fill",
        "gh p${x#|}r create --fill",
        "gh p${x#\n}r create --fill",
        "x=${y:- echo } gh {pr,create} --fill",
        "x=$[ echo ] gh {pr,create} --fill",
        "f() { :; }; x=${y:- echo } gh pr create --fill",
    ],
)
def test_expansions_with_blanks_inside_a_word_are_refused(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# `)` inside `${...}` does not end the command substitution around it in
# bash. The parser refuses it before it can end the substitution, instead of
# leaving these commands to the hint judge.
@pytest.mark.parametrize(
    "command",
    [
        "x=$(echo ${y:-)}) gh pr create --fill",
        "echo $(echo ${x:-)}) gh pr create --fill",
    ],
)
def test_parenthesis_inside_a_parameter_refuses_the_command(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
        assert result.reason == "UNMODELED_EXPANSION", (base, result)


# The parser cannot match bash's extent for these expansions: `$${` is `$$`
# and a literal brace, a line continuation joins `$` to `{` or `[`, `$[` nests
# brackets, a leading blank or `|` makes the bash 5.3 command substitution
# `${ command; }` or `${|command;}`, double quotes nest inside `${...}`, an
# arithmetic context counts parentheses, a subscript `${name[` runs to its
# matching `]` even past a `}`, and `@P` and `$(` run code from inside the
# expansion. Each refuses the command whatever the hint judge would find.
# bash 5.1 runs `gh pr create` in all of them except the four bash 5.3 forms
# and the two `$((` forms, which it rejects as a bad substitution or a syntax
# error.
@pytest.mark.parametrize(
    "command",
    [
        "echo $${ ; gh pr create --fill ; echo }",
        "echo $$[ ; gh pr create --fill ; echo ]",
        "echo $${\ngh pr create --fill\necho }",
        "echo $${\ngh pr create --fill\necho }\n)",
        "x=$\\\n{y:- echo } gh pr create --fill",
        "x=$\\\n[ echo ] gh pr create --fill",
        "x=$[ g[0] ||echo ] gh pr create --fill",
        "x=$[g[0] ||echo ] gh pr create --fill",
        "echo ${x[}'$(gh pr create --fill)']}",
        "echo ${!x[}'$(gh pr create --fill)']}",
        "x=${x[}'$(gh pr create --fill)']}",
        "${ gh pr create --fill; }",
        "echo ${ gh pr create --fill }; }",
        'echo "${ gh pr create --fill; }"',
        'echo "${| gh pr create --fill; }"',
        "echo \"${x#'\"'}\"; gh pr create --fill\n'",
        "x='$(gh pr create --fill)'; echo ${x@P}",
        "x='$(gh pr create --fill)'; echo \"${x@P}\"",
        'echo "${x:-$(gh pr create --fill)}"',
        'echo "${x:-`gh pr create --fill`}"',
        "x=1; (( ${x:-(} + 1 )); gh pr create --fill",
        "x=1; (( \"${x#'\"'}\" )); gh pr create --fill\n'",
        "echo $(( ${x:-(} + 1 )); gh pr create --fill",
        'echo "$(( ${x:-(} + 1 ))"; gh pr create --fill',
    ],
)
def test_unmodeled_expansions_refuse_a_reachable_pr_create(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
        assert result.reason == "UNMODELED_EXPANSION", (base, result)


# A script handed to `bash -c` or `eval` is read the same way.
@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'echo $${ ; gh pr create --fill ; echo }'",
        "eval 'echo $${ ; gh pr create --fill ; echo }'",
    ],
)
def test_unmodeled_expansions_in_shell_scripts_are_refused(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# The function definition fails the parser first, so the hint judge decides.
# It refuses the same expansions instead of reading past them. bash 5.1 runs
# `gh pr create` in all of them except the last, a syntax error there.
@pytest.mark.parametrize(
    "command",
    [
        "f() { :; }; echo $${ ; gh pr create --fill ; echo }",
        "f() { :; }; x=$[ g[0] ||echo ] gh pr create --fill",
        "f() { :; }; x=$\\\n[ echo ] gh pr create --fill",
        "f() { :; }; echo ${x[}'$(gh pr create --fill)']}",
        "f() { :; }; echo \"${x#'\"'}\"; gh pr create --fill\n'",
        "f() { :; }; x='$(gh pr create --fill)'; echo ${x@P}",
        "f() { :; }; x=1; (( ${x:-(} + 1 )); gh pr create --fill",
        "f() { :; }; x=1; (( \"${x#'\"'}\" )); gh pr create --fill\n'",
        'f() { :; }; echo "$(( ${x:-(} + 1 ))"; gh pr create --fill',
    ],
)
def test_hint_judge_refuses_unmodeled_expansions(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
        assert result.reason == "PARSE_ERROR", (base, result)


def test_unmodeled_expansion_is_refused_without_the_hint_judge():
    from pre_pr_tribunal import shell_scan

    assert "UNMODELED_EXPANSION" in shell_scan._ALWAYS_AMBIGUOUS_FAILURES


# The cost of refusing without analysis: these cannot create a PR but are
# refused, and are better written without braces.
@pytest.mark.parametrize(
    "command",
    [
        "for i in {1..5}; do echo $i; done",
        "mkdir -p src/{api,web}",
        "mkdir -p {src,test}",
        "cp file{,.bak}",
        "touch {a,b}.txt",
        "ls *.{py,md}",
        "cat {a..c} {d..f} {g..i}",
        "cat {a,b} {c,d} {e,f}",
        r"cp \${a,b} x",
        "rtk {x,y{z,gh}} pr create",
        "gh pr view {1,2}",
        "bash -c {'echo hi',x}",
        "env -u {X,Y} make",
        "nice -n {5,10} make",
    ],
)
def test_brace_words_outside_data_commands_are_refused_even_without_gh(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)
        assert result.reason == "BRACE_EXPANSION", (base, result)


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        pytest.param("gh pr " + "*" * 200 + "z", ScanKind.AMBIGUOUS_CANDIDATE, id="gh-pr-200-stars-z"),
        # Issue #312: every match ends in z, so none is create or new.
        pytest.param(
            "rtk gh pr " + "*" * 200 + "z", ScanKind.NO_MATCH, id="rtk-gh-pr-200-stars-z"
        ),
        pytest.param(
            "rtk " + "gh $a " * 2000,
            ScanKind.AMBIGUOUS_CANDIDATE,
            id="rtk-2000-gh-var",
        ),
        pytest.param("rtk gh " + "-R " * 2046 + "x", ScanKind.NO_MATCH, id="rtk-gh-2046-repo-options"),
        pytest.param("A=$x " * 4000 + "true", ScanKind.NO_MATCH, id="4000-dynamic-assignments"),
        # Issue #312: every match starts with x and ends in z, so none fills a
        # role.
        pytest.param(
            "rtk " + ("x" + "*" * 4090 + "z ") * 60,
            ScanKind.NO_MATCH,
            id="rtk-60-long-star-runs",
        ),
        pytest.param(
            "rtk " + ("{0..31}x" + "*" * 4000 + "z ") * 2,
            ScanKind.AMBIGUOUS_CANDIDATE,
            id="rtk-2-braced-long-star-runs",
        ),
        pytest.param(
            "rtk " + ("{0..31}x" + "*" * 4000 + "z ") * 4,
            ScanKind.AMBIGUOUS_CANDIDATE,
            id="rtk-4-braced-long-star-runs-exhaust-budget",
        ),
        pytest.param(
            "rtk "
            + ("{" + ",".join(f"a{n:02d}" for n in range(64)) + "}" + "*" * 3800 + "/gh ")
            * 60,
            ScanKind.AMBIGUOUS_CANDIDATE,
            id="rtk-60-wide-braced-star-runs",
        ),
        # Repeated long path patterns remain bounded at both input sizes. Every
        # match ends in three digits (#312), so 20 of them fill no role; 40
        # exhaust the match budget, which then assumes any word.
        pytest.param(
            "rtk " + "".join("*" * 4000 + f"{n:03d} " for n in range(20)),
            ScanKind.NO_MATCH,
            id="20-long-path-patterns",
        ),
        pytest.param(
            "rtk " + "".join("*" * 4000 + f"{n:03d} " for n in range(40)),
            ScanKind.AMBIGUOUS_CANDIDATE,
            id="40-long-path-patterns",
        ),
    ],
)
def test_expansion_heavy_commands_finish_quickly(command, kind):
    started = time.perf_counter()
    result = scan_pr_create(command, expected_base="master")
    elapsed = time.perf_counter() - started
    assert result.kind is kind, result
    assert elapsed < 1.0, elapsed


# #294: a shell that reads its commands from stdin runs text the scanner never
# reads as commands, fed or inherited, so it is refused whatever that text is.
_STDIN_SHELLS = [
    "echo 'gh pr create --fill' | bash",
    "bash <<< 'gh pr create --fill'",
    "bash <<'EOF'\ngh pr create --fill\nEOF",
    "printf 'gh pr create --fill' | sh",
    "echo 'hg rp etaerc' | rev | bash",
    "cat <<'EOF' | bash\ngh pr create --fill\nEOF",
    "<<< 'gh pr create --fill' bash",
    "sh -s <<< 'gh pr create --fill'",
    "bash -s -- arg <<< 'gh pr create --fill'",
    "bash -xs <<< 'gh pr create --fill'",
    "bash -x <<< 'gh pr create --fill'",
    "bash -- <<< 'gh pr create --fill'",
    "bash /dev/stdin <<< 'gh pr create --fill'",
    "bash -- /dev/stdin <<< 'gh pr create --fill'",
    "bash //dev//stdin <<< 'gh pr create --fill'",
    "bash /tmp/../dev/fd/0 <<< 'gh pr create --fill'",
    "bash /proc/self/fd/0 <<< 'gh pr create --fill'",
    "bash /dev/std* <<< 'gh pr create --fill'",
    "f=/dev/stdin; bash \"$f\" <<< 'gh pr create --fill'",
    "zsh <<< 'gh pr create --fill'",
    "ksh <<< 'gh pr create --fill'",
    "mksh <<< 'gh pr create --fill'",
    "source /dev/stdin <<< 'gh pr create --fill'",
    ". /dev/stdin <<< 'gh pr create --fill'",
    "builtin source /dev/stdin <<< 'gh pr create --fill'",
    "exec bash <<< 'gh pr create --fill'",
    "env bash <<< 'gh pr create --fill'",
    "nohup bash <<< 'gh pr create --fill'",
    "timeout 5 bash <<< 'gh pr create --fill'",
    "coproc bash",
    "{ bash; } <<< 'gh pr create --fill'",
    "(bash) <<< 'gh pr create --fill'",
    "f() { bash; }; f <<< 'gh pr create --fill'",
    "bash -c 'bash' <<< 'gh pr create --fill'",
    "echo 'gh pr create --fill' | echo $(bash)",
    "bash -s gh pr create < run.sh",
    "x=-s; bash \"$x\" <<< 'gh pr create --fill'",
    "echo 'gh pr create --fill' | bash \"$x\"",
    "cat <<'EOF' | source \"$f\"\ngh pr create --fill\nEOF",
]


@pytest.mark.parametrize("command", _STDIN_SHELLS)
def test_shells_reading_stdin_are_refused(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


@pytest.mark.parametrize("command", _STDIN_SHELLS)
def test_hint_judge_refuses_shells_reading_stdin(command):
    # A stray `)` makes the parser fail, so the hint judge decides alone.
    result = scan_pr_create(command + "\necho x)")
    assert result == ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


@pytest.mark.parametrize(
    "command",
    [
        "echo 'ls' | bash",
        "bash <<< 'ls'",
        "bash <<'EOF'\nls\nEOF",
        "bash",
        "sh -i",
        "bash < ./run.sh",
    ],
)
def test_shells_reading_stdin_are_refused_even_without_gh(command):
    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "SHELL_STDIN_SCRIPT"
    )


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'ls'",
        "bash ./run.sh",
        "bash './scripts/task[1].sh'",
        'bash -- "$A/x.sh" arg',
        'bash -- "$x" | cat',
        "bash --version",
        'bash --version "$query"',
        "source /dev/null",
        "bash -c 'source /dev/null'",
        'case "$c" in node|bash) echo hi ;; esac',
        "bash -euo pipefail ./run.sh arg",
        "bash -O extglob --norc run.sh",
        "echo 'gh pr create --fill' | cat",
        "cat <<'EOF'\ngh pr create --fill\nEOF",
        "python3 - <<'EOF'\nprint(1)\nEOF",
        "source ./env.sh",
        ". .venv/bin/activate",
        '. "$T/state.env"',
    ],
)
def test_shells_with_a_script_stay_no_match(command):
    for text in (command, command + "\necho x)"):
        assert scan_pr_create(text).kind is ScanKind.NO_MATCH, text


@pytest.mark.parametrize("shell", ["zsh", "ksh", "mksh"])
def test_more_shells_have_their_scripts_scanned(shell):
    command = f"{shell} -c 'gh pr create --fill'"
    # The floor (the scanner before #294) reads these as no_match, so the two
    # verdicts disagree and the command is refused rather than judged pr_create.
    assert scan_pr_create(command).kind is not ScanKind.NO_MATCH
    assert scan_pr_create(command, expected_base="master").kind is not ScanKind.NO_MATCH
    assert scan_pr_create(command + "\necho x)") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR"
    )


# #294: echo, printf, :, true and false print their words only while the command
# leaves them alone. A function, an alias, a definition imported from the
# environment or sourced, or `enable` can make them run those words, so they may
# no longer carry an unquoted `gh ... pr create`. A path, or a launcher such as
# env or nohup, runs a program the gate cannot read either.
_DATA_COMMANDS_CARRYING_PR_CREATE = [
    "echo gh pr create --fill",
    "echo gh pr create --base master",
    ": gh pr create",
    "false gh pr create",
    "printf /usr/bin/gh pr create",
    "time printf gh pr create",
    "if true; then printf gh pr create; fi",
    "case x in *) printf gh pr create ;; esac",
    "env -S 'printf' gh pr create",
    "nohup printf /usr/bin/gh pr create --base master",
    "builtin printf /usr/bin/gh pr create --base master",
    "coproc printf gh pr create --base master",
    'function builtin { "${@:2}"; }; builtin echo gh pr create --fill',
    "printf '%s\\n' gh pr create",
    "true gh pr create --fill",
    "echo {gh,} pr create --fill",
    "./launch/echo gh pr create --fill",
    "/bin/echo gh pr create --fill",
    "/tmp/x/printf gh pr create --fill",
    "../bin/: gh pr create --fill",
    'echo() { "$@"; }; echo gh pr create --fill',
    'function true { "$@"; }; true gh pr create --fill',
    'function printf() { "$@"; }; printf gh pr create --fill',
    ':() { "$@"; }; : gh pr create --fill',
    "alias echo=eval\necho gh pr create --fill",
    "enable -n echo; echo gh pr create --fill",
    'eval "$(printf \'\\x65cho() { "$@"; }\')"; echo gh pr create --fill',
    "shopt -s expand_aliases; BASH_ALIASES[echo]=eval\necho gh pr create --fill",
    "$(echo gh pr create) --fill",
    "BASH_ENV=./defs.sh bash -c 'echo gh pr create --fill'",
]


@pytest.mark.parametrize("command", _DATA_COMMANDS_CARRYING_PR_CREATE)
def test_data_commands_may_not_carry_pr_create_words(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


@pytest.mark.parametrize("command", _DATA_COMMANDS_CARRYING_PR_CREATE)
def test_hint_judge_refuses_data_commands_carrying_pr_create_words(command):
    result = scan_pr_create(command + "\necho x)")
    assert result == ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


# Review fix (A-R1-001): bash expands an alias on a lone `{` before it reads the
# word as a reserved word, so `{` may stand for gh. Treating it as a group must
# not let the words after it form `pr create` unrefused.
_ALIASED_BRACE_RUNS_PR_CREATE = [
    "shopt -s expand_aliases; alias '{=gh'\n{ pr create --fill",
    'shopt -s expand_aliases; alias "{=gh"\n{ pr create --base master',
]


@pytest.mark.parametrize("command", _ALIASED_BRACE_RUNS_PR_CREATE)
def test_lone_brace_that_may_stand_for_gh_is_refused(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result == ScanResult(
            ScanKind.AMBIGUOUS_CANDIDATE, "DYNAMIC_PR_ARGUMENT"
        ), (base, result)


@pytest.mark.parametrize("command", ["{ echo hi; }", "{ gh pr list; }", "{ pr list; }"])
def test_lone_brace_groups_without_pr_create_stay_no_match(command):
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base).kind is ScanKind.NO_MATCH


# Review fix (A-R2-001): the lone `{` branch kept only half of the condition the
# group was refused with before. A `{` aliased to a launcher (`alias '{=env -u'`)
# runs the word after it, so `gh ... pr create` anywhere in the group refuses it.
_BRACE_GROUPS_THAT_MAY_HOLD_PR_CREATE = [
    "shopt -s expand_aliases; alias '{=env -u'\n{ gh gh pr create --fill",
    "{ gh gh pr create --base master; }",
    "{ gh pr list gh pr create --fill; }",
    "! { gh gh pr create --fill",
    "{ { gh gh pr create --fill; }; }",
    "{ exec -a x gh gh pr create --fill; }",
]


@pytest.mark.parametrize("command", _BRACE_GROUPS_THAT_MAY_HOLD_PR_CREATE)
def test_lone_brace_group_that_may_hold_pr_create_is_refused(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result == ScanResult(
            ScanKind.AMBIGUOUS_CANDIDATE, "DYNAMIC_PR_ARGUMENT"
        ), (base, result)


# Only sh, bash and dash named directly have their options modeled. The words of
# any other shell, or of a shell busybox runs, are still judged as a launcher's
# words, as they were before the shell branch handled them.
_SHELL_WORDS_THAT_MAY_RUN_PR_CREATE = [
    "zsh -c gh pr create",
    "busybox sh -c gh pr create",
    "busybox bash -c gh pr create",
    "toybox sh -c gh pr new",
]


@pytest.mark.parametrize("command", _SHELL_WORDS_THAT_MAY_RUN_PR_CREATE)
def test_shell_words_that_may_run_pr_create_are_refused(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


# The hint judge follows the parser, which refuses a word that may be gh as a
# shell option's value or as a source operand.
_HINT_GH_AS_SHELL_VALUE_OR_SOURCE_OPERAND = [
    "source gh pr create",
    ". gh pr create --fill",
    "builtin source gh pr create",
    "nohup sh --rcfile gh pr create",
    "busybox sh --rcfile gh pr create",
    "zsh --init-file gh pr create",
    "nohup sh -o gh pr create",
    "sh --rcfile gh pr create",
]


@pytest.mark.parametrize("command", _HINT_GH_AS_SHELL_VALUE_OR_SOURCE_OPERAND)
def test_hint_judge_refuses_gh_as_shell_value_or_source_operand(command):
    for base in (None, "master"):
        result = scan_pr_create(command + "\necho x)", expected_base=base)
        assert result == ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR"), (
            base,
            result,
        )


@pytest.mark.parametrize(
    "command",
    [
        "sh -c 'gh pr list'",
        "zsh -c 'echo hi'",
        "busybox sh -c 'echo hi'",
        "bash --rcfile rc x",
        "source ./x.sh",
        "sh --rcfile rc x\necho x)",
        "source ./x.sh\necho x)",
        "nohup sh -o vi x\necho x)",
    ],
)
def test_shell_and_source_forms_without_gh_stay_no_match(command):
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base).kind is ScanKind.NO_MATCH


def test_quoted_shell_script_still_reaches_the_pr_create_judgment():
    assert scan_pr_create("bash -c 'gh pr create --base master'") == ScanResult(
        ScanKind.PR_CREATE, None
    )


@pytest.mark.parametrize(
    "command",
    [
        "echo hello",
        'echo "gh pr create --fill"',
        "printf '%s\\n' done",
        "true",
        "/bin/echo hello",
        "f() { :; }; echo hello",
        "./launch/echo hello",
        '"$(echo ls)" -l',
        '"$(echo git)" status',
    ],
)
def test_data_commands_without_pr_create_words_stay_no_match(command):
    for text in (command, command + "\necho x)"):
        assert scan_pr_create(text).kind is ScanKind.NO_MATCH, text


@pytest.mark.parametrize("command", ["echo gh pr list", "printf '%s\\n' gh pr view"])
def test_data_command_words_that_cannot_form_pr_create_stay_no_match(command):
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base).kind is ScanKind.NO_MATCH


@pytest.mark.parametrize(
    "command",
    [
        "echo {gh,pr} create",
        "printf '%s\\n' {gh,pr,create}",
        ": {gh,pr,create}",
        "echo {1..3}",
        "printf '%s\\n' {a,b}",
    ],
)
def test_brace_words_of_printing_builtins_are_refused(command):
    # A redefined echo runs whatever its brace words become.
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result == ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "BRACE_EXPANSION")


# #294 review round 1: more ways a shell's commands or its startup file come
# from stdin, each refused in both parsers.
_STDIN_SHELLS_ROUND_1 = [
    "source <(echo 'gh pr create --fill')",
    ". <(printf '%s\\n' 'gh pr create --fill')",
    "bash <(echo 'gh pr create --fill')",
    "x=-s; bash \"$x\" < <(echo 'gh pr create --fill')",
    "x=-s; bash \"$x\" < ./input",
    'declare -x "B""ASH_ENV=/dev/stdin"; bash -c true <<< \'gh pr create --fill\'',
    "ENV=/dev/stdin sh -i -c true <<< 'gh pr create --fill'",
    "bash -ic true <<< 'gh pr create --fill'",
    "bash --rcfile /dev/stdin -i -c true <<< 'gh pr create --fill'",
    "echo 'gh pr create --fill' | rbash",
    "rbash <<< 'gh pr create --fill'",
    "echo 'gh pr create --fill' | ash",
    "echo 'gh pr create --fill' | busybox sh",
    "busybox ash <<< 'gh pr create --fill'",
    "x=-s; echo 'gh pr create --fill' |& bash \"$x\"",
    "x=-s; echo 'gh pr create --fill' |\nbash \"$x\"",
    "x=-s; echo 'gh pr create --fill' | # c\nbash \"$x\"",
    "echo 'gh pr create --fill' |\nbash \"${x--s}\"",
    "bash ~/../../../../../../../../../dev/stdin <<< 'gh pr create --fill'",
    "source ~/../../../../../../../../../dev/stdin <<< 'gh pr create --fill'",
    "PATH=/dev:$PATH . stdin <<< 'gh pr create --fill'",
    "PATH=/dev:$PATH bash stdin <<< 'gh pr create --fill'",
]


@pytest.mark.parametrize("command", _STDIN_SHELLS_ROUND_1)
def test_round_1_stdin_shells_are_refused(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


@pytest.mark.parametrize("command", _STDIN_SHELLS_ROUND_1)
def test_hint_judge_refuses_round_1_stdin_shells(command):
    result = scan_pr_create(command + "\necho x)")
    assert result == ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


@pytest.mark.parametrize(
    "command",
    [
        "BASH_ENV=/dev/stdin bash -c true <<< 'gh pr create --fill'",
        "read -r BASH_ENV <<< /dev/stdin; export BASH_ENV; bash -c true <<< 'gh pr create --fill'",
        "env BASH_ENV=/dev/stdin bash -c true <<< 'gh pr create --fill'",
        "echo 'gh pr create --fill' | BASH_ENV=/dev/stdin bash -c true",
        "export BASH_ENV=/dev/stdin; bash -c true <<< 'gh pr create --fill'",
        "BASH_ENV=<(echo 'gh pr create --fill') bash -c true",
        "BASH_ENV=/dev/stdin bash -c true < ./input",
    ],
)
def test_bash_env_with_a_fed_shell_is_refused(command):
    # BASH_ENV names a file every non-interactive bash runs first. The ways to
    # set it cannot all be listed, so a command that names it may not also feed
    # a shell's stdin or hold a process substitution.
    for text in (command, command + "\necho x)"):
        for base in (None, "master"):
            result = scan_pr_create(text, expected_base=base)
            assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (text, base, result)


@pytest.mark.parametrize(
    "command",
    [
        "echo 'gh pr create --fill' | bash",
        "bash <<< 'gh pr create --fill'",
        "bash -s gh pr create < run.sh",
        "BASH_ENV=/dev/stdin bash -c true <<< 'gh pr create --fill'",
        "sh -s",
        "bash /dev/stdin",
        "zsh",
        "bash -ic true",
        "echo 'gh pr create --fill' | rbash",
        "x=-s; echo 'gh pr create --fill' |& bash \"$x\"",
        "PATH=/dev:$PATH bash stdin <<< 'gh pr create --fill'",
    ],
)
def test_stdin_shells_are_refused_by_name(command):
    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "SHELL_STDIN_SCRIPT"
    )


@pytest.mark.parametrize(
    "command",
    [
        "bash ./run.sh < input.txt",
        "cat data | bash ./process.sh",
        "source ~/.bashrc",
        ". ~/.nvm/nvm.sh",
        "bash run.sh",
        "source env.sh",
        "ENV=production node app.js",
        "bash -lc 'echo ok'",
        "bash --rcfile ./rc -c 'echo ok'",
        "ls |\n  grep x",
        "echo hi | cat\nbash ./run.sh",
        "diff <(ls a) <(ls b)",
        "exec -a myname sleep 1",
        "env -u FOO ls",
        "/usr/bin/time -o out.txt make",
        "busybox ls",
        'echo "$a" "$b" "$c"',
        'nohup bash -- "$F/run.sh" > "$F/run.log" 2>&1 < /dev/null &',
        "setsid nohup bash run-chain.sh > chain.log 2>&1 < /dev/null &",
        'x=./run.sh; bash -- "$x" < /dev/null',
        'echo "cd=$(type -t cd) BASH_ENV=[${BASH_ENV-}] ENV=[${ENV-}]"',
        "env | grep -c -E '^(BASH_ENV|ENV)=.+'",
        'echo "$BASH_ENV"',
        "BASH_ENV=/tmp/startup bash -c 'echo ok'",
        'echo "$BASH_ENV" | cat',
    ],
)
def test_round_1_scripts_and_unrelated_commands_stay_no_match(command):
    for text in (command, command + "\necho x)"):
        assert scan_pr_create(text).kind is ScanKind.NO_MATCH, text


# A launcher's own option values are words a function of that name may run.
_LAUNCHER_VALUES_CARRYING_PR_CREATE = [
    "exec -a gh pr create --fill",
    "env -u gh pr create --fill",
    "env -C gh pr create --fill",
    "time -o gh pr create --fill",
    "/usr/bin/time -o gh pr create --fill",
    "eval time -o gh pr create --fill",
    "nohup time -o /usr/bin/gh pr create --base master",
    "coproc time -o gh pr create --base master",
    "timeout 2 time -o /usr/bin/gh pr create --base master",
    'function -o { "$@"; }; time -o gh pr create --fill',
    'exec() { "${@:2}"; }; exec -a gh pr create --fill',
    'g=gh; echo "$g" pr create --fill',
    'echo() { "$@"; }; g=gh; echo "$g" pr create --fill',
    'env -u "$g" pr create --fill',
]


@pytest.mark.parametrize("command", _LAUNCHER_VALUES_CARRYING_PR_CREATE)
def test_launcher_values_may_not_carry_pr_create_words(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


@pytest.mark.parametrize("command", _LAUNCHER_VALUES_CARRYING_PR_CREATE)
def test_hint_judge_refuses_launcher_values_carrying_pr_create_words(command):
    result = scan_pr_create(command + "\necho x)")
    assert result == ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR")


def test_braced_parameters_that_could_form_pr_create_are_refused():
    # echo has no exemption, and three ${...} words could be gh pr create.
    assert scan_pr_create("echo ${a} ${b} ${c}") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "UNKNOWN_LAUNCHER"
    )


# A-R3-001: a function definition or a case pattern makes the parser fail, and
# the hint judges the command. There coproc and builtin reach a launcher's value
# slot, where a one-word gh option before pr was read as taking `pr` as its
# value. The scanner the #294 change started from refused all of these.
_REFUSED_BEFORE_294_ONE_WORD_GH_OPTIONS = [
    'exec() { shift; "$@"; }; coproc exec -a gh --repo=o/r pr create',
    "f() { :; }; builtin exec -a gh --repo=o/r pr create",
    "f() { :; }; coproc time -o gh --hostname=github.com pr create",
    'env() { shift; "$@"; }; coproc env -u gh -Ro/r pr create',
    "case x in x) coproc exec -la gh --help pr create;; esac",
    "f() { :; }; builtin builtin env --chdir gh --version pr new",
    "f() { :; }; builtin time --output gh --config=c pr create",
    "f() { :; }; coproc env --unset gh -x pr create",
]


@pytest.mark.parametrize("command", _REFUSED_BEFORE_294_ONE_WORD_GH_OPTIONS)
def test_commands_refused_before_294_stay_refused(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result == ScanResult(
            ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR"
        ), (base, result)


# The floor is shell_scan.py of d12f61d, the base the #294 change started from,
# byte for byte. It changes only by copying a merged revision of shell_scan.py
# byte for byte; the digest is then
# `git show <rev>:hooks/pre_pr_tribunal/shell_scan.py | sha256sum`.
_FLOOR_SHA256 = "2609333552998ac024ce62afa694f9ebd445766e53aad54ec887ff220f4f4363"


def test_floor_is_a_byte_copy_of_a_merged_scanner():
    floor = Path(shell_scan.__file__).with_name("shell_scan_floor.py")
    assert hashlib.sha256(floor.read_bytes()).hexdigest() == _FLOOR_SHA256


def _set_own_verdict(monkeypatch, outcome):
    monkeypatch.setattr(shell_scan, "_scan_context", lambda *args, **kwargs: outcome)


_REFUSED_BY_THE_FLOOR = "f() { :; }; coproc exec -a gh -R o/r pr create"


@pytest.mark.parametrize(
    "scanner", [shell_scan, shell_scan.shell_scan_floor], ids=["primary", "floor"]
)
def test_an_unexpected_scan_error_blocks_at_the_public_gate(scanner, monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise ValueError("unexpected scanner error")

    monkeypatch.setattr(scanner, "_scan_context", fail)
    command = "printf notes"
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base) == ScanResult(
            ScanKind.AMBIGUOUS_CANDIDATE, "SCAN_FAILURE"
        )
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS
    assert decision.reason == "SCAN_FAILURE"


@pytest.mark.parametrize(
    ("own", "command"),
    [
        (ScanResult(ScanKind.PR_CREATE), "echo hi"),
        (ScanResult(ScanKind.NO_MATCH), "gh pr create --fill"),
    ],
)
def test_verdicts_that_disagree_are_refused(monkeypatch, own, command):
    # One gate call site lets no_match through, another lets only pr_create.
    _set_own_verdict(monkeypatch, own)
    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "SCAN_DISAGREEMENT"
    )


def test_a_stricter_refusal_outranks_the_cd_split_reason(monkeypatch):
    # The gate retries the rest of a command after `cd <abs> &&` only for
    # UNSAFE_PR_CONTEXT, so any other refusal reason wins.
    _set_own_verdict(
        monkeypatch, ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "UNSAFE_PR_CONTEXT")
    )
    assert scan_pr_create(_REFUSED_BY_THE_FLOOR) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "PARSE_ERROR"
    )


def test_verdicts_that_agree_pass_through():
    assert scan_pr_create("gh pr create --fill") == ScanResult(ScanKind.PR_CREATE)
    cd = "cd /tmp/x && PATH=/usr/bin:/bin /usr/bin/gh pr create --base master"
    assert scan_pr_create(cd, expected_base="master") == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "UNSAFE_PR_CONTEXT"
    )


# An unquoted heredoc delimiter makes bash expand the body before the command
# runs, so a substitution there runs a command just as one in a word does.
_HEREDOC_BODY_SUBSTITUTIONS = [
    "cat <<EOF\n$(gh pr create --fill)\nEOF",
    "cat <<-EOF\n\t$(gh pr create --fill)\n\tEOF",
    "cat <<EOF\n`gh pr create --fill`\nEOF",
    "cat <<EOF\n${x:-$(gh pr create --fill)}\nEOF",
    "cat <<EOF\n$(( $(gh pr create --fill) ))\nEOF",
    "cat <<A <<B\na\nA\n$(gh pr create --fill)\nB",
    "x=$(cat <<EOF\n$(gh pr create --fill)\nEOF\n)",
    "cat <<EOF\nhello $(gh pr create --fill) bye\nEOF",
    "cat <<EOF; echo done\n$(gh pr create --fill)\nEOF",
    "cat <<EOF\n$(\ngh pr create --fill\n)\nEOF",
    "cat <<EOF\n$(bash)\nEOF",
    # bash expands a body that reaches the end of the input without its
    # delimiter, too.
    "cat <<EOF\n$(gh pr create --fill)",
]


@pytest.mark.parametrize("command", _HEREDOC_BODY_SUBSTITUTIONS)
def test_unquoted_heredoc_body_substitutions_are_scanned(command):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (base, result)


@pytest.mark.parametrize("command", _HEREDOC_BODY_SUBSTITUTIONS)
def test_hint_judge_scans_unquoted_heredoc_body_substitutions(command):
    result = scan_pr_create(command + "\necho x)")
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, result


@pytest.mark.parametrize(
    "command",
    [
        # Any quoting of the delimiter, a backslash included, keeps the body
        # unexpanded, and so does a backslash before `$`.
        "cat <<'EOF'\n$(gh pr create --fill)\nEOF",
        'cat <<"EOF"\n$(gh pr create --fill)\nEOF',
        "cat <<E\\OF\n$(gh pr create --fill)\nEOF",
        "cat <<EOF\n\\$(gh pr create --fill)\nEOF",
        "cat <<EOF\ngh pr create --fill\nEOF",
        "cat <<EOF\nbuilt on $(date) by ${USER}\nEOF",
        "cat <<EOF\n\"quoted $(date)\" and 'single'\nEOF",
    ],
)
def test_heredoc_bodies_that_run_no_pr_command_stay_no_match(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH
    assert scan_pr_create(command + "\necho x)").kind is ScanKind.NO_MATCH


def test_hint_judge_refuses_a_heredoc_body_it_cannot_queue():
    # A body the hint cannot queue would go unread, so it refuses.
    oversized = "cat <<EOF\n$(:)" + "x" * (shell_scan.MAX_COMMAND_BYTES + 10) + "\nEOF"
    assert shell_scan._has_unquoted_candidate_hint(oversized)
    assert not shell_scan._has_unquoted_candidate_hint("cat <<EOF\n$(:)xx\nEOF")


# Where bash and the scanner could end a heredoc body at different lines, or
# where the fallback cannot find a substitution's end, the command is refused
# rather than modeled.
_HEREDOC_BOUNDARY_REFUSALS = [
    # A delimiter holding an expansion.
    'cat <<$(echo "x")\n$(gh pr create --fill)\n$(echo "x")\n\n',
    'cat <<$"EOF"\nEOF\ngh pr create --fill\n$EOF\n',
    "cat <<$'EOF'\nEOF\ngh pr create --fill\n$EOF",
    'cat <<"$(x)"\n$(x)\ngh pr create --fill\n\n',
    "cat <<$((1))\n$((1))\ngh pr create --fill\n\n",
    "cat <<`x`\n`x`\ngh pr create --fill\n\n",
    # `<<-` with a delimiter that starts with a tab.
    "cat <<-'\tEOF'\n\tEOF\ngh pr create --fill\nEOF\n",
    # A body line that a backslash joins with the next one.
    "cat <<EOF\nEO\\\nF\ngh pr create --fill\nEOF\n",
    "cat <<EOF\nEOF\\\n\ngh pr create --fill\nEOF\n",
    "cat <<-EOF\n\tEO\\\nF\ngh pr create --fill\nEOF\n",
    # Inside a substitution, bash also ends the body at the delimiter followed
    # by the closing character.
    "x=$(cat <<'EOF'\nbody\nEOF)\ngh pr create --fill\n",
    "x=$(cat <<EOF\nbody\nEOF)\ngh pr create --fill\n",
    "x=`cat <<'EOF'\nbody\nEOF`\ngh pr create --fill\n",
    # Substitutions whose end a scan without a parse misplaces.
    "cat <<EOF\n$(: # )\ngh pr create --fill\n)\nEOF",
    "cat <<EOF\n$(cat <<X\n)\nX\ngh pr create --fill\n)\nEOF",
    'cat <<EOF\n$(echo "$(echo ")")"; gh pr create --fill)\nEOF',
]


@pytest.mark.parametrize("command", _HEREDOC_BOUNDARY_REFUSALS)
def test_heredoc_boundaries_bash_may_read_differently_are_refused(command):
    for text in (command, command + "\necho x)"):
        result = scan_pr_create(text)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, (text, result)


@pytest.mark.parametrize(
    "command",
    [
        "x=$(cat <<'EOF'\nfix: subject\n\nbody text\nEOF\n)\necho \"$x\"",
        "cat <<EOF\npath C:\\\\\nEOF",
        "cat <<'EOF'\nfoo \\\nbar\nEOF",
        "cat <<EOF\nsee `ls` and $(date)\nEOF",
    ],
)
def test_ordinary_heredoc_bodies_stay_no_match(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH
    assert scan_pr_create(command + "\necho x)").kind is ScanKind.NO_MATCH


def test_nested_heredocs_are_judged_in_bounded_time():
    # Each level's body holds the next level, so a scan that re-reads every
    # body would take time quadratic in the length. The fixed-width delimiters
    # keep any delimiter from starting another level's delimiter line, which
    # the parser would refuse on its own.
    depth = 2000
    text = "".join("cat <<D%05d\n$(" % level for level in range(depth))
    text += "true" + "".join("\n)\nD%05d" % level for level in reversed(range(depth)))
    started = time.monotonic()
    result = scan_pr_create(text + "\n")
    assert time.monotonic() - started < 2.0
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE


# bash keeps a heredoc pending across a `( )` subshell and reads its body at
# the next line break, inside or after the subshell. It also ends a backtick
# substitution at its first backtick, even one inside a heredoc body. The
# scanner reads each group on its own, so these shapes, which bash runs, are
# refused.
_HEREDOC_NESTING_REFUSALS = [
    # A subshell closes before the line break that starts the body.
    "(cat <<'EOF')\nit's\nEOF\ngh pr create --fill\necho '\n",
    "(cat <<EOF)\nit's $(gh pr create --fill)\nEOF\necho '\n",
    # A line break inside a subshell while an outer heredoc is pending.
    "cat <<'EOF'; (echo a\nit's\nEOF\ngh pr create --fill)\necho '\n",
    "cat <<EOF; (echo a\nit's $(gh pr create --fill)\nEOF\n)\necho '\n",
    "cat <<EOF; (echo a\nEOF\n)\ngh pr create --fill\nEOF\n",
    # A heredoc inside backticks.
    "x=`cat <<'EOF'\n`; gh pr create --fill; y=`\nEOF\n`\n",
    "x=`cat <<EOF\n$(echo '`; gh pr create --fill; y=`')\nEOF\n`\n",
    "x=`echo $(cat <<'EOF'\n`; gh pr create --fill; y=`\nEOF\n)`\n",
]

# The same boundaries in `$( )` and backticks, which bash 5.1 ends with a
# syntax error, are refused rather than modeled.
_HEREDOC_NESTING_UNMODELED = [
    "x=$(cat <<EOF)\nit's $(gh pr create --fill)\nEOF\necho '\n",
    "cat <<'EOF'; x=$(echo a\nit's\nEOF\ngh pr create --fill)\necho '\n",
    "cat <<'EOF'; x=`echo a\nit's\nEOF\ngh pr create --fill`\necho '\n",
]


@pytest.mark.parametrize(
    "command", _HEREDOC_NESTING_REFUSALS + _HEREDOC_NESTING_UNMODELED
)
def test_heredocs_across_group_boundaries_are_refused(command):
    result = scan_pr_create(command)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, result
    assert shell_scan._has_unquoted_candidate_hint(command)


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m \"$(cat <<'EOF'\nfix: subject\n\nmentions gh pr create --fill\nEOF\n)\"",
        "x=$(cat <<EOF\nhello $(date)\nEOF\n)\necho \"$x\"",
        "(cat <<'EOF'\nbody\nEOF\n)",
        "cat <<EOF; (echo a)\nbody\nEOF",
        "x=`date`; cat <<'EOF'\n`\nEOF",
    ],
)
def test_heredocs_read_within_one_group_stay_no_match(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH
    assert not shell_scan._has_unquoted_candidate_hint(command)


# bash ends a `$( )`, `( )`, `<( )` or `>( )` group at the `)` that pairs with
# its `(`. A case pattern's `)` pairs with none, and the hint does not pair a
# `(` that follows a word (a function definition, an extglob, an array
# assignment). A `((` or `$((` whose inner `)` is not followed by `)` is a
# subshell or a command substitution to bash, not arithmetic. The scanner
# refuses these instead of modeling them, so these shapes, which bash runs, are
# refused.
_GROUP_PAREN_REFUSALS = [
    # A case pattern inside a group.
    'echo "$(case a in a) gh pr create --fill ;; esac)"\n',
    "cat <<EOF\n$(case a in a) gh pr create --fill ;; esac)\nEOF\n",
    "cat <<'EOF'; x=$(case a in a) echo\ngh pr create --fill\nEOF\n;; esac)\n",
    "cat <<'EOF'; cat <(case a in a) echo\ngh pr create --fill\nEOF\n;; esac)\n",
    # A `(` after a word inside a group.
    'echo "$(f() { :; }; gh pr create --fill)"\n',
    "echo $(( $(f() { :; }; gh pr create --fill >&2; echo 1) + 1 ))\n",
    "cat <<'EOF'; x=$(f() { :; }\ngh pr create --fill\nEOF\n)\n",
    "x=$(f() { cat <<'EOF'; }; f)\ngh pr create --fill\nEOF\n",
    'echo "$(a=(1 2); gh pr create --fill)"\n',
    # bash runs this one with extglob on.
    'echo "$(echo @(a|b); gh pr create --fill)"\n',
    # A `((` or `$((` that bash reads as a subshell or command substitution.
    "((gh pr create --fill) )\n",
    "x=$((echo a); gh pr create --fill)\n",
    "echo $(( $((echo a); gh pr create --fill) ))\n",
]


@pytest.mark.parametrize(
    "command",
    _GROUP_PAREN_REFUSALS
    + [
        # The refusal does not depend on what the group runs.
        "x=$(case a in a) echo hi;; esac)\n",
        "x=$(f() { echo hi; }; f)\n",
        "x=$((echo a); echo b)\n",
    ],
)
def test_parens_bash_pairs_differently_are_refused(command):
    result = scan_pr_create(command)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, result
    assert shell_scan._has_unquoted_candidate_hint(command)


@pytest.mark.parametrize(
    "command",
    ["x=$(f() { echo hi; }; f)\n", "x=$(f () { echo hi; }; f)\n"],
)
def test_parser_refuses_a_paren_after_a_word_in_a_group(command):
    # The parser refuses it itself rather than leaving it to the hint.
    result = scan_pr_create(command)
    assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE, result
    assert result.reason == "UNMODELED_EXPANSION", result


@pytest.mark.parametrize(
    "command",
    [
        "x=$(cat <(echo a))\n",
        'echo "$(cmp -s <(echo a) <(echo b))"\n',
        "(diff <(echo a) <(echo b))\n",
        "case a in a) echo hi;; esac\n",
        "f() { echo hi; }; f\n",
        "x=$(echo 'case')\n",
        'echo "$((1+2))"\n',
        "x=$(( (a+b) * 2 ))\n",
        'echo "$(( $((1)) + 1 ))"\n',
        'for ((i=0;i<3;i++)); do echo "$i"; done\n',
        "(( (1) )) && echo ok\n",
        "n=$((n + $(echo 2)))\n",
    ],
)
def test_parens_bash_pairs_the_same_way_stay_no_match(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH
    assert not shell_scan._has_unquoted_candidate_hint(command)


@pytest.mark.parametrize(
    "operand",
    [
        ">{} value",
        "<<<{} value",
        "<<{}\nvalue\n{}\n",
    ],
)
def test_case_redirect_operand_in_a_group_is_conservatively_refused(
    operand, tmp_path
):
    keyword = "case"
    command = "x=$(printf " + operand.format(keyword, keyword) + ")\n"

    assert shell_scan._scan_own(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "UNMODELED_EXPANSION"
    )
    assert shell_scan._has_unquoted_candidate_hint(command)
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base).kind is (
            ScanKind.AMBIGUOUS_CANDIDATE
        )
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


@pytest.mark.parametrize(
    "operand",
    [
        ">'{}' value",
        "<<<'{}' value",
        "<<'{}'\nvalue\n{}\n",
    ],
)
def test_quoted_case_redirect_operand_in_a_group_stays_data(operand, tmp_path):
    keyword = "case"
    command = "x=$(printf " + operand.format(keyword, keyword) + ")\n"

    assert shell_scan._scan_own(command).kind is ScanKind.NO_MATCH
    assert not shell_scan._has_unquoted_candidate_hint(command)
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base).kind is ScanKind.NO_MATCH
    decision = evaluate_gate(tmp_path, command)
    assert not decision.block
    assert decision.code is GateCode.NOT_PR_CREATE


def test_backquote_boundary_precedes_inner_single_quote_state(tmp_path):
    command = "x=`printf '`' rest`\n"

    assert shell_scan._scan_own(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "UNMODELED_EXPANSION"
    )
    assert shell_scan._has_unquoted_candidate_hint(command)
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base).kind is (
            ScanKind.AMBIGUOUS_CANDIDATE
        )
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


def test_heredoc_hint_visits_each_active_substitution(monkeypatch, tmp_path):
    command = "cat <<EOF\n$(:) ordinary's text\n# narrative marker\n`:`\nEOF\n"
    visited = []
    original = shell_scan._scan_parsed_context

    def record_context(context, *args, **kwargs):
        words = [
            token.word.text
            for token in context.tokens
            if token.kind == "WORD" and token.word is not None
        ]
        visited.append(words)
        return original(context, *args, **kwargs)

    monkeypatch.setattr(shell_scan, "_scan_parsed_context", record_context)

    assert not shell_scan._has_unquoted_candidate_hint(command)
    assert visited == [[":"], [":"]]
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base).kind is ScanKind.NO_MATCH
    decision = evaluate_gate(tmp_path, command)
    assert not decision.block
    assert decision.code is GateCode.NOT_PR_CREATE


@pytest.mark.parametrize(
    ("preceding", "trace_prompt", "startup_unknown", "startup_xtrace"),
    [
        pytest.param("export PS4=trace", True, False, False, id="trace-export"),
        pytest.param("PS4=trace", True, False, False, id="trace-assignment"),
        pytest.param("export SHELLOPTS", False, False, True, id="options-export"),
        pytest.param("env export SHELLOPTS", False, False, True, id="wrapped-options-export"),
        pytest.param('export -- "$setting"', True, True, True, id="export"),
        pytest.param('declare -x -- "$setting"', True, True, True, id="declare"),
        pytest.param('typeset -x -- "$setting"', True, True, True, id="typeset"),
        pytest.param('export -- THEME="$setting"', False, False, False, id="known-name"),
    ],
)
def test_prior_environment_reaches_later_nested_data(
    preceding, trace_prompt, startup_unknown, startup_xtrace, monkeypatch
):
    command = f"{preceding}; value=$(printf notes)"
    expected = shell_scan._ShellEnvironment(
        startup_file_unknown=startup_unknown,
        trace_prompt_set=trace_prompt,
        startup_xtrace=startup_xtrace,
    )
    budget = shell_scan._Budget()
    context = shell_scan._Parser(command, budget).parse(depth=0)
    nested_environments = []
    original = shell_scan._scan_simple_command

    def record_environment(tokens, depth, current_budget, *args, **kwargs):
        words = [
            token.word.text
            for token in tokens
            if token.kind == "WORD"
            and token.role == "NORMAL"
            and token.word is not None
        ]
        if words == ["printf", "notes"]:
            nested_environments.append(current_budget.environment)
        return original(tokens, depth, current_budget, *args, **kwargs)

    monkeypatch.setattr(shell_scan, "_scan_simple_command", record_environment)

    assert not shell_scan._scan_parsed_context(
        context, budget, inherited_stdin=False
    )
    assert nested_environments == [expected]
    hint = shell_scan._StreamingHint(command, shell_scan._HintWork(), inherited_stdin=False)
    assert not hint.run()
    assert hint.frames[0].environment == expected


def test_hint_heredoc_child_receives_inherited_pipeline_input(monkeypatch):
    inherited_input = []
    original = shell_scan._scan_parsed_context

    def record_input(context, *args, **kwargs):
        inherited_input.append(kwargs["inherited_stdin"])
        return original(context, *args, **kwargs)

    monkeypatch.setattr(shell_scan, "_scan_parsed_context", record_input)

    assert not shell_scan._hint_heredoc_has_candidate(
        "$(:)\n",
        inherited_stdin=True,
        environment=shell_scan._ShellEnvironment(),
    )
    assert inherited_input == [True]


def test_public_hint_preserves_input_for_each_pending_heredoc(monkeypatch):
    command = (
        "cat <<LEFT\n$(: left)\nLEFT\n"
        "printf notes | cat <<RIGHT\n$(: right)\nRIGHT\n"
    )
    visited = []
    original = shell_scan._scan_parsed_context

    def record_input(context, *args, **kwargs):
        words = [
            token.word.text
            for token in context.tokens
            if token.kind == "WORD" and token.word is not None
        ]
        if words and words[0] == ":":
            visited.append((words[1], kwargs["inherited_stdin"]))
        return original(context, *args, **kwargs)

    monkeypatch.setattr(shell_scan, "_scan_parsed_context", record_input)

    assert not shell_scan._has_unquoted_candidate_hint(command)
    assert visited == [("left", False), ("right", True)]


def test_env_split_child_receives_inherited_input(monkeypatch):
    inherited_input = []
    original = shell_scan._scan_simple_command

    def record_input(tokens, *args, **kwargs):
        inherited_input.append(kwargs["piped"])
        return original(tokens, *args, **kwargs)

    monkeypatch.setattr(shell_scan, "_scan_simple_command", record_input)
    budget = shell_scan._Budget()

    shell_scan._scan_env_split_string(
        shell_scan._Word("printf\\_notes"),
        [],
        0,
        budget,
        None,
        inherited_stdin=True,
    )
    assert inherited_input == [True]


def test_hint_env_split_preserves_arguments_and_trailing_file_input(monkeypatch):
    calls = []
    original = shell_scan._scan_env_split_string

    def record_split(word, suffix, *args, inherited_stdin, **kwargs):
        calls.append((word.text, [arg.text for arg in suffix], inherited_stdin))
        return original(word, suffix, *args, inherited_stdin=inherited_stdin, **kwargs)

    monkeypatch.setattr(shell_scan, "_scan_env_split_string", record_split)
    work = shell_scan._HintWork()
    scanner = shell_scan._StreamingHint(
        "env -S 'printf\\_%s' 'two words' < ./input.txt",
        work,
        inherited_stdin=False,
    )

    assert not scanner.run()
    assert calls == [("printf\\_%s", ["two words"], True)]


def test_env_split_with_unmodeled_argument_boundaries_is_ambiguous():
    command = "env -S 'printf notes; printf more' tail"

    assert scan_pr_create(command) == ScanResult(
        ScanKind.AMBIGUOUS_CANDIDATE, "ENV_SPLIT_STRING"
    )
    assert shell_scan._has_unquoted_candidate_hint(command)


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("$formatter ./notes", id="unbraced-parameter"),
        pytest.param("${formatter} ./notes", id="braced-parameter"),
        pytest.param("value=$(( '1)' + 1 ))", id="arithmetic-quote"),
        pytest.param('value=$(( items["key"] + 1 ))', id="array-index"),
        pytest.param('display() { "$1"; }; display notes', id="function-parameter"),
        pytest.param('function display { "$formatter"; }; display', id="function-body"),
        pytest.param('display() { :; }; "$formatter"', id="function-then-dynamic-command"),
        pytest.param('"$formatter" <<< "notes"', id="here-string"),
        pytest.param('printf notes | "$formatter"', id="piped-command"),
        pytest.param('env -- "$formatter" < ./notes', id="wrapped-input"),
        pytest.param("bash --rcfile /dev/fd/6 ./script", id="startup-file-option"),
        pytest.param("source ../dev/fd/6 < ./notes", id="relative-input-descriptor"),
        pytest.param('printf notes | ("$formatter")', id="piped-group"),
        pytest.param("PS4=trace bash -x -c ':'", id="trace-prompt"),
        pytest.param("env 'BASH_FUNC_display%%=' true", id="imported-function"),
        pytest.param('export "$setting"; bash -c "printf notes" < ./notes', id="dynamic-export"),
    ],
)
def test_unresolved_execution_context_is_refused_by_the_gate(command, tmp_path):
    for base in (None, "master"):
        result = scan_pr_create(command, expected_base=base)
        assert result.kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert shell_scan._has_unquoted_candidate_hint(command)
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


def _fixture_words(*words):
    return [
        shell_scan._Token(
            "WORD", index, index + 1,
            word=shell_scan._Word(word) if isinstance(word, str) else word,
        )
        for index, word in enumerate(words)
    ]


def _parsed_command_fixture(monkeypatch, tokens):
    # Inject the parser's word roles rather than running an input command.
    command = "review-fixture"
    parse = shell_scan._Parser.parse

    def parse_fixture(parser, depth, terminator=None):
        if parser.command == command:
            return shell_scan._Context(depth=depth, tokens=tokens)
        return parse(parser, depth, terminator)

    monkeypatch.setattr(shell_scan._Parser, "parse", parse_fixture)
    return command


@pytest.mark.parametrize(
    ("prefix", "assignment", "redirected", "denied"),
    [
        pytest.param(("review-data",), False, False, True, id="argument"),
        pytest.param(("cd",), False, False, True, id="directory-argument"),
        pytest.param(("exec", "-a"), False, False, True, id="wrapper-option-value"),
        pytest.param(("command",), True, False, True, id="wrapped-assignment-shaped-argument"),
        pytest.param(("env",), True, False, True, id="environment-argument"),
        pytest.param(("review-data",), False, True, False, id="redirect-operand"),
        pytest.param((), True, False, False, id="shell-assignment"),
    ],
)
def test_word_splitting_guard_respects_argument_role(
    prefix, assignment, redirected, denied, monkeypatch, tmp_path
):
    text = "REVIEW_FIELD=value" if assignment else "review-value"
    word = shell_scan._Word(
        text, quoted=True, dynamic=True, assignment=assignment, may_expand_to_multiple_words=True
    )
    token = _fixture_words(word)[0]
    tokens = _fixture_words(*prefix)
    if redirected:
        tokens.append(shell_scan._Token("REDIR", -1, -1, value=">"))
        token.role = "REDIR"
    tokens.append(token)
    command = _parsed_command_fixture(monkeypatch, tokens)
    kind = ScanKind.AMBIGUOUS_CANDIDATE if denied else ScanKind.NO_MATCH

    for base in (None, "master"):
        assert shell_scan._scan_own(command, expected_base=base).kind is kind
        assert scan_pr_create(command, expected_base=base).kind is kind
    assert evaluate_gate(tmp_path, command).block == denied

    hint = shell_scan._StreamingHint("", shell_scan._HintWork(), inherited_stdin=False)
    frame = hint.frames[-1]
    for literal in prefix:
        frame.started = True
        frame.chars = list(literal)
        assert not hint._finish_word(frame)
    if redirected:
        frame.skip_operand = "REDIR"
        frame.saved_phase = frame.phase
    frame.started = frame.quoted = frame.dynamic = frame.may_expand_to_multiple_words = True
    frame.assignment = assignment
    frame.chars = list(text)
    assert hint._finish_word(frame) == denied


@pytest.mark.parametrize("force_hint", [False, True], ids=["parsed", "byte-limit"])
@pytest.mark.parametrize(
    ("fragment", "denied"),
    [
        pytest.param('"prefix"$review_value', True, id="unquoted-fragment"),
        pytest.param('"prefix$review_value"', False, id="quoted-value"),
        pytest.param("$(printf note)", True, id="command-substitution"),
        pytest.param('"$(printf note)"', False, id="quoted-command-substitution"),
        pytest.param("`printf note`", True, id="backquote-substitution"),
        pytest.param('"`printf note`"', False, id="quoted-backquote-substitution"),
        pytest.param("$((1+2))", True, id="arithmetic-expansion"),
        pytest.param('"$((1+2))"', False, id="quoted-arithmetic-expansion"),
        pytest.param("*", True, id="unrestricted-pathname-expansion"),
        pytest.param("*.txt", False, id="literal-extension"),
        pytest.param("docs/**/notes-?.md", False, id="literal-extension-with-directories"),
        pytest.param("notes-[ab].txt", False, id="literal-extension-bracket-pattern"),
        pytest.param("${review_value}.txt", True, id="field-splitting-with-extension"),
        pytest.param('"notes-*.txt"', False, id="quoted-pattern"),
        pytest.param(r"notes-\*.txt", False, id="escaped-pattern"),
        pytest.param("notes[", False, id="literal-bracket"),
        pytest.param("@(note|draft)", True, id="extended-pattern"),
        pytest.param('"$@"', True, id="quoted-positional-list"),
        pytest.param('"$*"', False, id="quoted-positional-scalar"),
        pytest.param('"${review_values[@]}"', True, id="quoted-array-list"),
    ],
)
def test_expansion_cardinality_reaches_public_gate(fragment, denied, force_hint, monkeypatch, tmp_path):
    command = "review-data " + fragment
    if force_hint:
        monkeypatch.setattr(shell_scan, "MAX_COMMAND_BYTES", len(command.encode()) - 1)

    assert shell_scan._has_unquoted_candidate_hint(command) == denied
    kind = ScanKind.AMBIGUOUS_CANDIDATE if denied else ScanKind.NO_MATCH
    for base in (None, "master"):
        assert shell_scan._scan_own(command, expected_base=base).kind is kind
        assert scan_pr_create(command, expected_base=base).kind is kind
    assert evaluate_gate(tmp_path, command).block == denied


def test_fixed_suffix_glob_summary_keeps_option_and_cardinality():
    parser = shell_scan._Parser("notes-*.txt", shell_scan._Budget())
    word, _, _ = parser._parse_word(0)

    assert shell_scan._compute_word_traits(word) == (
        shell_scan._TRAIT_OPTION | shell_scan._TRAIT_SEVERAL
    )
    suffix = shell_scan._summary_step(word, shell_scan._REACH_G)
    assert suffix & shell_scan._REACH_G
    assert suffix & shell_scan._REACH_GV
    assert not suffix & shell_scan._REACH_P


def test_fixed_suffix_glob_does_not_clear_pending_hint_state():
    frame = shell_scan._HintFrame(
        phase="COMMAND_ARGUMENTS",
        started=True,
        command_word_seen=True,
        shell_expansion=True,
        may_expand_to_multiple_words=True,
        gh_state=1,
        chars=list("notes-*.txt"),
    )
    hint = shell_scan._StreamingHint("", shell_scan._HintWork(), inherited_stdin=False)
    assert hint._finish_word(frame)


@pytest.mark.parametrize(
    "command",
    ["bash -c notes-*.txt", "eval notes-*.txt", "source notes-*.txt"],
)
def test_fixed_suffix_glob_keeps_script_operand_refusal(command):
    assert shell_scan._has_unquoted_candidate_hint(command)
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE


def test_leading_assignment_list_cannot_supply_command_arguments(monkeypatch):
    words = [
        shell_scan._Word(text, dynamic=True, assignment=True, may_expand_to_multiple_words=True)
        for text in ("FIRST=value", "SECOND=value")
    ]
    command = _parsed_command_fixture(monkeypatch, _fixture_words(*words))
    for base in (None, "master"):
        assert shell_scan._scan_own(command, expected_base=base).kind is ScanKind.NO_MATCH


@pytest.mark.parametrize(
    ("fragment", "may_expand_to_multiple_words"),
    [
        pytest.param("$name", True, id="unbraced"),
        pytest.param("${name}", True, id="braced"),
        pytest.param('"prefix"$name', True, id="mixed-quoting"),
        pytest.param('"$name"', False, id="quoted"),
        pytest.param(r"\$name", False, id="escaped"),
        pytest.param("price$", False, id="literal-dollar"),
        pytest.param("$[1+2]", True, id="legacy-arithmetic"),
        pytest.param('"$[1+2]"', False, id="quoted-legacy-arithmetic"),
    ],
)
def test_expansion_marker_matches_in_both_lexers(
    fragment, may_expand_to_multiple_words, monkeypatch
):
    parser = shell_scan._Parser(fragment, shell_scan._Budget())
    word, _, _ = parser._parse_word(0)
    assert word.may_expand_to_multiple_words == may_expand_to_multiple_words

    markers = []
    hint = shell_scan._StreamingHint(fragment, shell_scan._HintWork(), inherited_stdin=False)

    def record_word(frame):
        if frame.started:
            markers.append(frame.may_expand_to_multiple_words)
        frame.reset_word()
        return False

    monkeypatch.setattr(hint, "_finish_word", record_word)
    assert not hint.run()
    assert markers == [may_expand_to_multiple_words]


@pytest.mark.parametrize("unresolved", ["dynamic", "shell_expansion"])
def test_unresolved_inline_script_is_refused_without_candidate_text(
    unresolved, monkeypatch, tmp_path
):
    flags = {unresolved: True}
    script = shell_scan._Word("", **flags)
    if script.dynamic:
        script.nested.append(shell_scan._Context(depth=1))
    command = _parsed_command_fixture(monkeypatch, _fixture_words("bash", "-c", script))
    expected = ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "DYNAMIC_SHELL_SCRIPT")
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base) == expected
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS
    assert decision.reason == "DYNAMIC_SHELL_SCRIPT"

    hint = shell_scan._StreamingHint("", shell_scan._HintWork(), inherited_stdin=False)
    frame = shell_scan._HintFrame(phase="SHELL_SCRIPT", started=True, **flags)
    assert hint._finish_word(frame)


@pytest.mark.parametrize("unresolved", ["dynamic", "shell_expansion"])
@pytest.mark.parametrize(
    "value_option", [None, "--rcfile", "-o"], ids=["option", "file-option-value", "flag-value"]
)
def test_unresolved_shell_option_is_refused_before_script_classification(
    unresolved, value_option, monkeypatch, tmp_path
):
    flags = {unresolved: True}
    option = shell_scan._Word("review-option", **flags)
    prefix = ("bash", value_option) if value_option else ("bash",)
    command = _parsed_command_fixture(
        monkeypatch, _fixture_words(*prefix, option, "review-operand")
    )
    expected = ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "DYNAMIC_SHELL_SCRIPT")
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base) == expected
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS
    assert decision.reason == "DYNAMIC_SHELL_SCRIPT"

    hint = shell_scan._StreamingHint("", shell_scan._HintWork(), inherited_stdin=False)
    frame = shell_scan._HintFrame(
        phase="SHELL_OPTION_VALUE" if value_option else "SHELL_OPTION",
        shell_option=value_option or "",
        started=True,
        **flags,
    )
    assert hint._finish_word(frame)


@pytest.mark.parametrize("unresolved", ["dynamic", "shell_expansion"])
@pytest.mark.parametrize(
    ("wrapper", "boundary", "directory_unknown"),
    [
        pytest.param((), ";", True, id="same-shell"),
        pytest.param(("command",), ";", True, id="command"),
        pytest.param(("command", "--"), ";", True, id="command-terminator"),
        pytest.param(("command", "-v"), ";", False, id="command-lookup"),
        pytest.param(("builtin",), ";", True, id="builtin"),
        pytest.param(("time",), ";", True, id="shell-time"),
        pytest.param(("env", "--"), ";", True, id="env"),
        pytest.param(("env", "-S", "--"), ";", True, id="split-env"),
        pytest.param(
            ("env", "-C", "./project", "-S", "--"), ";", True, id="split-env-with-directory"
        ),
        pytest.param(("/usr/bin/env", "-S", "--"), "subshell", False, id="isolated-split-env"),
        pytest.param(("exec",), ";", True, id="exec"),
        pytest.param(("nice",), ";", True, id="nice"),
        pytest.param(("busybox",), ";", True, id="applet"),
        pytest.param(("coproc",), ";", True, id="coproc-word"),
        pytest.param(("/usr/bin/env", "--"), ";", True, id="path-env"),
        pytest.param(("command", "/usr/bin/env", "--"), ";", True, id="nested-path-env"),
        pytest.param(("/usr/bin/env", "--"), "subshell", False, id="isolated-path-env"),
        pytest.param(("exec",), "&", False, id="background-exec"),
        pytest.param((), "|", False, id="pipeline-left"),
        pytest.param((), "&", False, id="background"),
        pytest.param((), "subshell", False, id="subshell"),
    ],
)
def test_unresolved_executable_directory_uncertainty_keeps_scope(
    unresolved, wrapper, boundary, directory_unknown, monkeypatch, tmp_path
):
    flags = {unresolved: True}
    producer = _fixture_words(*wrapper, shell_scan._Word("review-program", **flags))
    if boundary == "subshell":
        child = shell_scan._Context(depth=1, tokens=producer)
        producer = [shell_scan._Token("NESTED", -1, -1, nested=child)]
    else:
        producer.append(shell_scan._Token("OP", -1, -1, value=boundary))
    command = _parsed_command_fixture(
        monkeypatch, producer + _fixture_words("bash", "./notes.sh")
    )
    expected = (
        ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "SHELL_STDIN_SCRIPT")
        if directory_unknown
        else ScanResult(ScanKind.NO_MATCH)
    )
    if wrapper == ("busybox",):
        # The scanner refuses the unresolved applet itself before the later
        # command (#312 review A-R1-002); the hint below still tracks the scope.
        expected = ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, "UNKNOWN_LAUNCHER")
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base) == expected
    assert evaluate_gate(tmp_path, command).block == directory_unknown

    work = shell_scan._HintWork()
    hint = shell_scan._StreamingHint("", work, inherited_stdin=False)
    if boundary == "subshell":
        hint._push_command(")", compound=True)
    frame = hint.frames[-1]
    for word in wrapper:
        frame.chars = list(word)
        frame.started = True
        assert not hint._finish_word(frame)
    frame.chars = list("review-program")
    frame.started = True
    setattr(frame, unresolved, True)
    assert not hint._end_command(frame, isolated=boundary in {"|", "&"})
    if boundary == "subshell":
        hint._pop_frame()
    environment = hint.frames[-1].environment
    assert environment.directory_unknown == directory_unknown
    consumer = shell_scan._StreamingHint(
        "bash ./notes.sh", work, inherited_stdin=boundary == "|", environment=environment
    )
    assert consumer.run() == directory_unknown


def test_literal_ansi_escape_in_inline_script_stays_inspectable():
    command = r"bash -c $'printf\nnotes'"
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH
    assert not shell_scan._has_unquoted_candidate_hint(command)


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("cd ./project; bash ./notes.sh", id="directory-change"),
        pytest.param(
            "cd /workspace/project && source ./settings", id="absolute-directory-relative-source"
        ),
        pytest.param("command pushd ./project; source ./settings", id="builtin-wrapper"),
        pytest.param("builtin popd; bash --rcfile=./settings -c ':'", id="startup-option"),
        pytest.param("env --chdir ./project bash ./notes.sh", id="env-long-option"),
        pytest.param("env -C./project bash ./notes.sh", id="env-short-attached"),
        pytest.param("nice env -C ./project bash ./notes.sh", id="nested-wrapper"),
        pytest.param(
            "env --chdir=./project -S 'bash ./notes.sh'", id="env-split-arguments"
        ),
        pytest.param("cd ./project; bash -c 'source ./settings'", id="inline-script"),
        pytest.param("cd ./project; eval 'bash ./notes.sh'", id="eval-invocation"),
        pytest.param("eval 'cd ./project; bash ./notes.sh'", id="eval-body"),
        pytest.param("source ./settings; bash ./notes.sh", id="sourced-directory-state"),
    ],
)
def test_relative_interpreter_path_requires_known_directory(command, tmp_path):
    # These strings are parsed as data. Their paths name ordinary fixture files.
    for base in (None, "master"):
        assert scan_pr_create(command, expected_base=base).kind is (
            ScanKind.AMBIGUOUS_CANDIDATE
        )
    assert shell_scan._has_unquoted_candidate_hint(command)
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("(cd ./project); bash ./notes.sh", id="subshell-local"),
        pytest.param("cd ./project | true; bash ./notes.sh", id="pipeline-local"),
        pytest.param("cd ./project & bash ./notes.sh", id="background-local"),
        pytest.param("env -C ./project true; bash ./notes.sh", id="wrapper-local"),
        pytest.param("env -C ./project -S 'printf notes'; bash ./notes.sh", id="split-wrapper-local"),
        pytest.param("cd ./project; bash /workspace/notes.sh", id="absolute-operand"),
        pytest.param(
            "cd /workspace/project && source /workspace/project/settings",
            id="absolute-directory-absolute-source",
        ),
        pytest.param("env --unset FIELD bash ./notes.sh", id="unchanged-directory"),
        pytest.param("eval 'printf notes'", id="literal-eval-data"),
    ],
)
def test_relative_interpreter_directory_scope_preserves_known_paths(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH
    assert not shell_scan._has_unquoted_candidate_hint(command)


@pytest.mark.parametrize(
    "command",
    [
        'printf "%s" "$formatter"',
        "value=$((items[0] + 1))",
        "display() { printf notes; }; display",
        "printf notes | (cat)",
        "bash -x -c ':'",
        "bash ./dev/setup.sh < ./notes",
        "source proc/settings < ./notes",
        "printf '%s' 'PS4=trace'; bash -x -c ':'",
    ],
    ids=[
        "quoted-argument", "literal-index", "static-function", "piped-data", "default-trace",
        "local-device-like-path", "local-process-like-path", "quoted-trace-prompt-text",
    ],
)
def test_resolved_data_execution_context_stays_no_match(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH
    assert not shell_scan._has_unquoted_candidate_hint(command)


@pytest.mark.parametrize(
    ("descriptor", "supplies_stdin"), [("0", True), ("1", False), ("2", False)]
)
def test_descriptor_duplication_records_the_input_side(descriptor, supplies_stdin):
    command = f"printf notes {descriptor}>&9"
    context = shell_scan._Parser(command, shell_scan._Budget()).parse(depth=0)

    assert shell_scan._redirects_stdin(context.tokens) is supplies_stdin


def test_hint_passes_inherited_input_to_queued_shell_script():
    work = shell_scan._HintWork()
    scanner = shell_scan._StreamingHint(
        "bash -c 'printf notes' < ./notes.txt", work, inherited_stdin=False
    )

    assert not scanner.run()
    assert work.pop() == ("printf notes", True, shell_scan._ShellEnvironment())


@pytest.mark.parametrize(
    ("option", "operand", "fed", "reads_descriptor"),
    [
        ("--rcfile", "../dev/fd/6", True, True),
        ("--rcfile", "../dev/fd/6", False, False),
        ("--init-file=/proc/self/fd/5", "", False, True),
        ("--rcfile", "dev/fd/6", True, False),
        ("--rcfile", "./settings", True, False),
        ("--rcfile", "/dev/null", False, False),
    ],
)
def test_shell_startup_file_option_recognizes_descriptor_paths(option, operand, fed, reads_descriptor):
    assert shell_scan._shell_option_reads_descriptor(option, operand, fed=fed) is reads_descriptor


def test_environment_scan_recognizes_dynamic_startup_settings():
    assert shell_scan._shell_environment('export "$setting"').startup_file_unknown
    assert shell_scan._is_exported_function_assignment("BASH_FUNC_display%%=")
    assert not shell_scan._shell_environment("export THEME=light").startup_file_unknown
    assert not shell_scan._is_exported_function_assignment("BASH_FUNCTION_THEME=light")


@pytest.mark.parametrize(
    "command",
    [
        """env -- 'PS4=trace' bash -x -c ':'""",
        """PS4=trace bash -o "$mode" -c ':'""",
    ],
    ids=["env-option-terminator", "unknown-shell-option"],
)
def test_explicit_trace_prompt_resolves_shell_options_conservatively(command):
    assert scan_pr_create(command).kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert shell_scan._has_unquoted_candidate_hint(command)


@pytest.mark.parametrize("force_hint", [False, True], ids=["regular", "byte-limit"])
@pytest.mark.parametrize(
    ("command", "regular_reason"),
    [
        pytest.param(
            "SHELLOPTS=errexit:xtrace bash ./notes.sh", "UNMODELED_EXPANSION", id="prefix"
        ),
        pytest.param(
            "env -- 'SHELLOPTS=xtrace' bash ./notes.sh",
            "UNMODELED_EXPANSION",
            id="option-terminator",
        ),
        pytest.param(
            'env SHELLOPTS="$saved_options" bash ./notes.sh',
            "UNMODELED_EXPANSION",
            id="unknown-value",
        ),
        pytest.param(
            'SHELLOPTS=xtrace "$display" ./notes.txt',
            "UNMODELED_EXPANSION",
            id="unknown-executable",
        ),
        pytest.param(
            "SHELLOPTS=xtrace ./display-* ./notes.txt",
            "UNMODELED_EXPANSION",
            id="glob-executable",
        ),
        pytest.param(
            'SHELLOPTS=xtrace busybox "$applet" ./notes.txt',
            "UNMODELED_EXPANSION",
            id="unknown-applet",
        ),
        pytest.param(
            "export SHELLOPTS; bash ./notes.sh", "UNMODELED_EXPANSION", id="export"
        ),
        pytest.param(
            "command export SHELLOPTS; bash ./notes.sh",
            "UNMODELED_EXPANSION",
            id="direct-writer",
        ),
        pytest.param(
            "nice SHELLOPTS=xtrace bash ./notes.sh", "UNMODELED_EXPANSION", id="wrapper"
        ),
        pytest.param(
            "env -S 'SHELLOPTS=xtrace' bash ./notes.sh", "ENV_SPLIT_STRING", id="split-prefix"
        ),
        pytest.param(
            "env --split-string='--' SHELLOPTS=xtrace bash ./notes.sh",
            "ENV_SPLIT_STRING",
            id="split-suffix",
        ),
        pytest.param(
            "SHELLOPTS=xtrace env -S 'bash ./notes.sh'",
            "ENV_SPLIT_STRING",
            id="split-inherits",
        ),
        pytest.param(
            'env -S"$saved_options" printf notes', "ENV_SPLIT_STRING", id="unknown-short-split"
        ),
        pytest.param(
            'env --split-string="$saved_options" printf notes',
            "ENV_SPLIT_STRING",
            id="unknown-long-split",
        ),
    ],
)
def test_unresolved_startup_trace_is_refused(
    command, regular_reason, force_hint, monkeypatch, tmp_path
):
    if force_hint:
        monkeypatch.setattr(shell_scan, "MAX_COMMAND_BYTES", len(command.encode()) - 1)
    reason = "COMMAND_LIMIT" if force_hint else regular_reason
    for base in (None, "master"):
        expected = ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, reason)
        assert shell_scan._scan_own(command, expected_base=base) == expected
        assert scan_pr_create(command, expected_base=base) == expected
    assert shell_scan._has_unquoted_candidate_hint(command)
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS
    assert decision.reason == reason


@pytest.mark.parametrize(
    "command",
    [
        "SHELLOPTS=errexit:posix bash ./notes.sh",
        'SHELLOPTS=pipefail "$display" ./notes.txt',
        "env -S 'SHELLOPTS=pipefail' bash ./notes.sh",
        "printf 'SHELLOPTS=xtrace'; bash ./notes.sh",
        "env SHELLOPTS=xtrace printf notes; bash ./notes.sh",
        "env -S 'SHELLOPTS=xtrace' printf notes; bash ./notes.sh",
        "(env export SHELLOPTS); bash ./notes.sh",
        "(export SHELLOPTS); bash ./notes.sh",
    ],
)
def test_startup_trace_tracks_the_shell_invocation_only(command):
    assert scan_pr_create(command).kind is ScanKind.NO_MATCH
    assert not shell_scan._has_unquoted_candidate_hint(command)


def test_piped_arithmetic_command_stays_data():
    command = "printf notes | ((1 + 1))"

    assert scan_pr_create(command).kind is ScanKind.NO_MATCH
    assert not shell_scan._has_unquoted_candidate_hint(command)


@pytest.mark.parametrize("force_hint", [False, True], ids=["regular", "byte-limit"])
@pytest.mark.parametrize("preceding", ["export PS4=trace", "PS4=trace"], ids=["export", "assignment"])
def test_prior_trace_prompt_is_checked_in_later_nested_shell(
    force_hint, preceding, monkeypatch, tmp_path
):
    command = f"{preceding}; (bash -x -c ':')"
    if force_hint:
        monkeypatch.setattr(shell_scan, "MAX_COMMAND_BYTES", len(command.encode()) - 1)
    reason = "COMMAND_LIMIT" if force_hint else "UNMODELED_EXPANSION"

    for base in (None, "master"):
        own = shell_scan._scan_own(command, expected_base=base)
        assert own == ScanResult(ScanKind.AMBIGUOUS_CANDIDATE, reason)
        assert scan_pr_create(command, expected_base=base).kind is ScanKind.AMBIGUOUS_CANDIDATE
    assert shell_scan._has_unquoted_candidate_hint(command)
    decision = evaluate_gate(tmp_path, command)
    assert decision.block
    assert decision.code is GateCode.COMMAND_AMBIGUOUS


@pytest.mark.parametrize(
    "preceding",
    [
        pytest.param("(export PS4=trace; printf notes)", id="nested-export"),
        pytest.param("(PS4=trace; printf notes)", id="nested-assignment"),
        pytest.param("PS4=trace printf notes", id="command-prefix"),
        pytest.param("env PS4=trace printf notes", id="env-prefix"),
    ],
)
def test_temporary_trace_prompt_stays_scoped(preceding):
    command = f"{preceding}; bash -x -c ':'"

    assert scan_pr_create(command).kind is ScanKind.NO_MATCH
    assert not shell_scan._has_unquoted_candidate_hint(command)


@pytest.mark.parametrize("parent_exports", [False, True], ids=["compacted", "checkpointed"])
def test_overflow_restores_parent_environment(monkeypatch, parent_exports):
    monkeypatch.setattr(shell_scan, "_HINT_FRAME_LIMIT", 1)
    scanner = shell_scan._StreamingHint("", shell_scan._HintWork(), inherited_stdin=False)
    environment = shell_scan._ShellEnvironment(trace_prompt_set=True, startup_xtrace=True)
    scanner._push_command(")")
    if parent_exports:
        scanner.overflow.command_environment = environment
        assert not scanner._end_command(scanner.overflow)
    scanner._push_command(")")
    scanner.overflow.command_environment = environment
    assert not scanner._end_command(scanner.overflow)
    scanner._pop_frame()

    initial = shell_scan._ShellEnvironment()
    assert scanner.overflow.environment == (environment if parent_exports else initial)
    assert scanner.overflow.entry_environment == initial
