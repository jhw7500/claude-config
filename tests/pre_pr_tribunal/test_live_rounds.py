"""The command that says whether a review round is running before an install or a fetch (#409)."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest


SKILL = Path(__file__).resolve().parents[2] / "skills" / "pre-pr-tribunal"
SCRIPT = SKILL / "scripts" / "live-rounds.py"
GO_ON, STOP = 0, 4
LIST = ".local/state/claude-config/round-scan/known-old-rounds.json"


@pytest.fixture
def host(tmp_path):
    """A made-up home folder, and a place outside it."""
    (tmp_path / "home").mkdir()
    (tmp_path / "elsewhere").mkdir()
    return tmp_path


def environment(host):
    clean = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    return {**clean, "HOME": str(host / "home"), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def run(host, *arguments, cwd=None, **more):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *map(str, arguments)],
        cwd=cwd or host, env={**environment(host), **more}, capture_output=True, text=True, timeout=60,
    )


def git(host, folder, *arguments):
    subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *arguments],
        env=environment(host), check=True, capture_output=True,
    )


def review(folder, state="in_progress", raw=None):
    """A .review folder as the CLI stores it: the state is gate.status, and there is no gate_status."""
    (folder / ".review").mkdir(parents=True)
    verdict = {"base": {"ref": "master"}, "gate": {"status": state, "blocking_count": 0}}
    (folder / ".review/verdict.json").write_text(json.dumps(verdict) if raw is None else raw, encoding="utf-8")
    return folder / ".review"


def repository(host, folder):
    folder.mkdir(parents=True)
    git(host, folder, "init", "-q", "-b", "master")
    git(host, folder, "commit", "-q", "--allow-empty", "-m", "first")
    return folder


def worktree(host, source, folder):
    git(host, source, "worktree", "add", "-q", "--detach", str(folder))
    return folder


def assert_stops_at(result, path):
    assert result.returncode == STOP, result.stdout + result.stderr
    assert any(line.startswith("STOP") and str(path) in line for line in result.stdout.splitlines()), result.stdout


def test_finished_rounds_and_a_review_without_a_verdict_do_not_stop(host):
    for state in ("pass", "fail", "inconclusive", "skipped"):
        review(host / "home" / state, state)
    (host / "home/only-a-lock/.review").mkdir(parents=True)

    result = run(host, "home")

    assert (result.returncode, "STOP" in result.stdout) == (GO_ON, False), result.stdout + result.stderr


def test_a_running_round_stops_at_any_depth(host):
    deep = review(host / "home" / "/".join("abcdefghijklmn"))

    assert_stops_at(run(host, "home"), deep)


@pytest.mark.parametrize("raw", [
    "{",
    "[]",
    "{}",
    '{"gate": null}',
    '{"gate": {"status": "paused"}}',
    '{"gate": {"status": null}}',
    '{"gate": {"status": ["pass"]}}',
    '{"gate_status": "pass"}',
])
def test_a_state_that_cannot_be_read_stops(host, raw):
    unreadable = review(host / "home/project", raw=raw)

    assert_stops_at(run(host, "home"), unreadable)


def test_a_verdict_that_is_not_a_file_stops(host):
    (host / "home/folder/.review/verdict.json").mkdir(parents=True)
    (host / "home/link/.review").mkdir(parents=True)
    (host / "home/link/.review/verdict.json").symlink_to("gone.json")

    result = run(host, "home")

    assert_stops_at(result, host / "home/folder/.review")
    assert_stops_at(result, host / "home/link/.review")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.parametrize("closed", ["project", "project/.review"])
def test_a_folder_that_cannot_be_read_stops(host, closed):
    review(host / "home/project", "pass")
    folder = host / "home" / closed
    folder.chmod(0)
    try:
        result = run(host, "home")
    finally:
        folder.chmod(0o700)

    assert_stops_at(result, folder)


def test_a_round_in_a_worktree_outside_home_stops(host):
    source = repository(host, host / "home/project")
    running = review(worktree(host, source, host / "elsewhere/tree"))

    assert_stops_at(run(host, "home"), running)


def test_a_round_in_a_worktree_of_a_bare_repository_stops(host):
    source = repository(host, host / "elsewhere/source")
    git(host, source, "clone", "-q", "--bare", str(source), str(host / "home/project.git"))

    running = review(worktree(host, host / "home/project.git", host / "elsewhere/tree"))

    assert_stops_at(run(host, "home"), running)


def test_a_round_in_a_worktree_inside_a_git_folder_stops(host):
    source = repository(host, host / "home/project")
    running = review(worktree(host, source, source / ".git/trees/one"))

    assert_stops_at(run(host, "home"), running)


def test_a_repository_that_git_cannot_list_stops(host):
    source = repository(host, host / "home/project")
    (source / ".git/config").write_text("[core\n", encoding="utf-8")

    assert_stops_at(run(host, "home"), source)


def test_a_git_entry_that_is_no_repository_does_not_stop(host):
    (host / "home/empty/.git").mkdir(parents=True)
    (host / "home/orphan").mkdir()
    (host / "home/orphan/.git").write_text("gitdir: /nowhere/at/all\n", encoding="utf-8")
    (host / "home/other").mkdir()
    (host / "home/other/.git").write_text("not a git file\n", encoding="utf-8")

    result = run(host, "home")

    assert result.returncode == GO_ON, result.stdout + result.stderr


def test_repository_mode_reads_every_worktree_and_shows_its_state(host):
    source = repository(host, host / "home/project")
    review(source, "pass")
    running = review(worktree(host, source, host / "elsewhere/tree"))

    for result in (run(host, "repository", cwd=source), run(host, "repository", host / "elsewhere/tree")):
        assert_stops_at(result, running)
        assert re.search(rf"(?m)^pass\b.*{re.escape(str(source))}", result.stdout), result.stdout
        assert "base master" in result.stdout


def test_repository_mode_ignores_other_repositories(host):
    source = repository(host, host / "home/project")
    review(repository(host, host / "home/other"))

    assert run(host, "repository", source).returncode == GO_ON
    assert run(host, "home").returncode == STOP


def test_git_settings_of_the_caller_do_not_choose_another_repository(host):
    source, other = repository(host, host / "home/project"), repository(host, host / "home/other")
    running = review(source)

    assert_stops_at(run(host, "repository", source, GIT_DIR=str(other / ".git")), running)


def test_repository_mode_stops_outside_a_repository(host):
    assert_stops_at(run(host, "repository", host / "elsewhere"), host / "elsewhere")


def exclude(host, *reviews):
    paths = host / "paths"
    paths.write_text("".join(f"{path}\n" for path in reviews), encoding="utf-8")
    return run(host, "exclude", paths)


def test_an_excluded_copy_does_not_stop_until_it_changes(host):
    source = repository(host, host / "home/project")
    old = review(source)

    assert exclude(host, old).returncode == GO_ON
    assert run(host, "home").returncode == GO_ON
    assert run(host, "repository", source).returncode == GO_ON

    (old / "inbox").mkdir()
    (old / "inbox/report.json").write_text("{}", encoding="utf-8")
    assert_stops_at(run(host, "home"), old)
    assert_stops_at(run(host, "repository", source), old)


def test_an_excluded_copy_leaves_every_other_round_blocking(host):
    old, running = review(host / "home/old"), review(host / "home/new")

    assert exclude(host, old).returncode == GO_ON

    result = run(host, "home")
    assert_stops_at(result, running)
    assert str(old) not in result.stdout


def test_an_excluded_copy_may_disappear(host):
    old = review(host / "home/old")
    assert exclude(host, old).returncode == GO_ON

    (old / "verdict.json").unlink()

    assert run(host, "home").returncode == GO_ON


def test_exclude_adds_nothing_when_one_path_is_not_blocking(host):
    old, done = review(host / "home/old"), review(host / "home/done", "pass")

    for paths in ((old, done), (old, host / "home/missing/.review"), ()):
        assert exclude(host, *paths).returncode != GO_ON
        assert not (host / "home" / LIST).exists()
    assert_stops_at(run(host, "home"), old)


def test_exclude_keeps_the_copies_that_are_listed(host):
    first, second = review(host / "home/first"), review(host / "home/second")

    assert exclude(host, first).returncode == GO_ON
    assert exclude(host, second).returncode == GO_ON

    assert set(json.loads((host / "home" / LIST).read_text(encoding="utf-8"))["rounds"]) == {str(first), str(second)}
    assert run(host, "home").returncode == GO_ON


@pytest.mark.parametrize("content", ["{", "{}", '{"rounds": []}'])
def test_a_list_that_cannot_be_read_never_lets_an_install_go_on(host, content):
    (host / "home" / LIST).parent.mkdir(parents=True)
    (host / "home" / LIST).write_text(content, encoding="utf-8")

    assert run(host, "home").returncode != GO_ON


@pytest.mark.parametrize("arguments", [(), ("everything",), ("home", "extra"), ("exclude",)])
def test_a_wrong_call_never_lets_an_install_go_on(host, arguments):
    assert run(host, *arguments).returncode != GO_ON


def rule(name):
    page = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    return " ".join(page.split(f"- **{name}:** ", 1)[1].split("\n- **", 1)[0].split())


def test_both_rules_name_the_command_and_its_mode():
    assert SCRIPT.is_file()
    assert "scripts/live-rounds.py\" home`" in rule("Installed files")
    assert "live-rounds.py exclude" in rule("Installed files")
    assert "`repository`" in rule("Fetching")
    for name in ("Installed files", "Fetching"):
        assert "only when it exits 0" in rule(name), name
