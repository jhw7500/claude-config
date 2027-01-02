"""The command that says whether a review round is running before an install or a fetch (#409)."""
import json
import os
from pathlib import Path
import re
import shutil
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
        ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "-c", "protocol.file.allow=always", *map(str, arguments)],
        env=environment(host), check=True, capture_output=True,
    )


def review(folder, state="in_progress", raw=None):
    """A .review folder as the CLI stores it: the state is gate.status, and there is no gate_status."""
    (folder / ".review").mkdir(parents=True)
    verdict = {"base": {"ref": "master"}, "gate": {"status": state, "blocking_count": 0}}
    (folder / ".review/verdict.json").write_text(json.dumps(verdict) if raw is None else raw, encoding="utf-8")
    return folder / ".review"


def repository(host, folder, *options):
    folder.mkdir(parents=True)
    git(host, folder, "init", "-q", "-b", "master", *options)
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


def empty_head(git_folder):
    (git_folder / "HEAD").write_text("", encoding="utf-8")


def close(git_folder):
    git_folder.chmod(0)


DAMAGE = pytest.mark.parametrize("damage", [
    empty_head,
    pytest.param(close, marks=pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")),
])


@DAMAGE
@pytest.mark.parametrize("outer", [False, True], ids=["alone", "inside another repository"])
def test_a_damaged_repository_stops(host, damage, outer):
    """Git calls it no repository, or answers for the repository around it, and its worktrees stay unseen."""
    if outer:
        repository(host, host / "home/outer")
    source = repository(host, host / "home/outer/project")
    review(worktree(host, source, host / "elsewhere/tree"))
    damage(source / ".git")
    try:
        result = run(host, "home")
    finally:
        (source / ".git").chmod(0o700)

    assert_stops_at(result, source)


@DAMAGE
def test_a_worktree_whose_own_git_folder_is_damaged_stops(host, damage):
    source = repository(host, host / "elsewhere/project")
    tree = worktree(host, source, host / "home/tree")
    damage(source / ".git/worktrees/tree")
    try:
        result = run(host, "home")
    finally:
        (source / ".git/worktrees/tree").chmod(0o700)

    assert_stops_at(result, tree)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_worktree_whose_repository_cannot_be_reached_stops(host):
    source = repository(host, host / "elsewhere/project")
    tree = worktree(host, source, host / "home/tree")
    close(source / ".git")
    try:
        result = run(host, "home")
    finally:
        (source / ".git").chmod(0o700)

    assert_stops_at(result, tree)


def test_a_home_folder_that_does_not_exist_never_lets_an_install_go_on(host):
    missing = host / "missing"

    assert_stops_at(run(host, "home", HOME=str(missing)), missing)


def test_a_git_entry_that_is_no_repository_does_not_stop(host):
    (host / "home/empty/.git").mkdir(parents=True)
    (host / "home/orphan").mkdir()
    (host / "home/orphan/.git").write_text("gitdir: /nowhere/at/all\n", encoding="utf-8")
    (host / "home/other").mkdir()
    (host / "home/other/.git").write_text("not a git file\n", encoding="utf-8")
    (host / "home/link").mkdir()
    (host / "home/link/.git").symlink_to("/nowhere/at/all")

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


def submodule(host):
    """Git names the git folder of a submodule in place of its checkout."""
    source = repository(host, host / "home/project")
    git(host, source, "submodule", "add", "-q", repository(host, host / "elsewhere/library"), "library")
    return source / "library", worktree(host, source / "library", host / "elsewhere/tree")


def separate(host):
    """The same with a git folder that lies apart."""
    checkout = repository(host, host / "home/project", "--separate-git-dir", host / "elsewhere/store")
    return checkout, worktree(host, checkout, host / "elsewhere/tree")


def moved(host):
    """Git names the folder that a worktree had before someone moved it by hand."""
    source = repository(host, host / "home/project")
    return worktree(host, source, host / "home/before").rename(host / "home/after"), source


def linked(host):
    """Git names only the folder that holds the git folder, not one that has a link to it."""
    source = repository(host, host / "home/project")
    (host / "home/second").mkdir()
    (host / "home/second/.git").symlink_to(source / ".git")
    return host / "home/second", source


@pytest.mark.parametrize("layout", [submodule, separate, moved, linked])
def test_repository_mode_sees_a_checkout_that_git_does_not_name(host, layout):
    checkout, other = layout(host)
    running = review(checkout)

    for folder in (checkout, other):
        assert_stops_at(run(host, "repository", folder), running)
    assert_stops_at(run(host, "home"), running)


@pytest.mark.parametrize("removed", [False, True], ids=["submodule of a worktree", "worktree of a removed submodule"])
def test_a_checkout_outside_home_that_only_a_git_folder_under_home_names_stops(host, removed):
    """The repository of a submodule lies in the git folder of the project around it."""
    checkout, tree = submodule(host)
    source = checkout.parent
    git(host, source, "commit", "-q", "-m", "submodule")
    if removed:
        git(host, source, "submodule", "deinit", "-q", "-f", "library")
    else:
        tree = worktree(host, source, host / "elsewhere/whole") / "library"
        git(host, tree.parent, "submodule", "update", "-q", "--init")
    running = review(tree)

    assert_stops_at(run(host, "home"), running)
    assert_stops_at(run(host, "repository", tree), running)


@pytest.mark.parametrize("how", ["git rm", "folder deleted", "worktree deleted"])
def test_a_submodule_without_its_checkout_stops_only_at_a_running_round(host, how):
    """git keeps the repository of such a submodule, and its setting still names the folder that is gone."""
    checkout, tree = submodule(host)
    source = checkout.parent
    git(host, source, "commit", "-q", "-m", "submodule")
    if how == "git rm":
        git(host, source, "rm", "-q", "library")
    elif how == "folder deleted":
        shutil.rmtree(checkout)
    else:
        whole = worktree(host, source, host / "elsewhere/whole")
        git(host, whole, "submodule", "update", "-q", "--init")
        tree = worktree(host, whole / "library", host / "elsewhere/other")
        shutil.rmtree(whole)

    for arguments in (("home",), ("repository", source)):
        result = run(host, *arguments)
        assert result.returncode == GO_ON, result.stdout + result.stderr

    running = review(tree)
    assert_stops_at(run(host, "home"), running)


def test_a_submodule_of_any_name_is_searched(host):
    library = repository(host, host / "elsewhere/library")
    source = repository(host, host / "home/project")
    git(host, source, "submodule", "add", "-q", "--name", "objects", library, "library")
    tree = worktree(host, source / "library", host / "elsewhere/tree")
    git(host, source, "submodule", "deinit", "-q", "-f", "library")
    running = review(tree)

    assert_stops_at(run(host, "home"), running)


@pytest.mark.parametrize("layout", [submodule, separate])
def test_repository_mode_sees_its_own_checkout_outside_home(host, layout):
    checkout, _ = layout(host)
    running = review(checkout)
    (host / "empty").mkdir()

    assert_stops_at(run(host, "repository", checkout, HOME=str(host / "empty")), running)


@pytest.mark.parametrize("relative", [False, True])
def test_a_round_in_a_working_folder_that_the_settings_name_stops(host, relative):
    source = repository(host, host / "home/project")
    (host / "elsewhere/files").mkdir()
    # A relative one starts at the git folder.
    git(host, source, "config", "core.worktree", "../../../elsewhere/files" if relative else host / "elsewhere/files")
    running = review(host / "elsewhere/files")

    for arguments in (("home",), ("repository", source)):
        assert_stops_at(run(host, *arguments), running)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_working_folder_that_cannot_be_reached_stops(host):
    source = repository(host, host / "home/project")
    files = host / "elsewhere/closed/files"
    files.mkdir(parents=True)
    git(host, source, "config", "core.worktree", files)
    files.parent.chmod(0)
    try:
        result = run(host, "home")
    finally:
        files.parent.chmod(0o700)

    assert_stops_at(result, host)


def test_repository_mode_stops_at_a_running_round_of_an_unknown_repository(host):
    source = repository(host, host / "home/project")
    unknown = review(host / "home/copy")
    done = review(host / "home/done", "pass")

    result = run(host, "repository", source)

    assert_stops_at(result, unknown)
    assert str(done) not in result.stdout


def test_repository_mode_ignores_other_repositories(host):
    source = repository(host, host / "home/project")
    review(repository(host, host / "home/other"))

    assert run(host, "repository", source).returncode == GO_ON
    assert run(host, "home").returncode == STOP


def test_git_settings_of_the_caller_do_not_choose_another_repository(host):
    source, other = repository(host, host / "home/project"), repository(host, host / "home/other")
    running = review(worktree(host, source, host / "elsewhere/tree"))
    settings = {"GIT_DIR": str(other / ".git"), "GIT_COMMON_DIR": str(other / ".git")}

    for arguments in (("home",), ("repository", source)):
        assert_stops_at(run(host, *arguments, **settings), running)
    assert run(host, "repository", other, **settings).returncode == GO_ON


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


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_copy_that_cannot_be_read_whole_is_never_excluded(host):
    old = review(host / "home/old")
    (old / "inbox").mkdir()
    (old / "inbox/report.json").write_text("{}", encoding="utf-8")
    try:
        (old / "inbox").chmod(0)
        refused = exclude(host, old)
        listed = (host / "home" / LIST).exists()
        (old / "inbox").chmod(0o700)
        assert exclude(host, old).returncode == GO_ON
        (old / "inbox").chmod(0)
        result = run(host, "home")
    finally:
        (old / "inbox").chmod(0o700)

    assert (refused.returncode != GO_ON, listed) == (True, False), refused.stdout
    assert_stops_at(result, old)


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


def test_a_copy_outside_home_can_be_excluded(host):
    source = repository(host, host / "elsewhere/project")
    old = review(source)
    assert_stops_at(run(host, "repository", source), old)

    assert exclude(host, old).returncode == GO_ON

    assert run(host, "repository", source).returncode == GO_ON


def test_exclude_takes_a_path_only_as_the_search_prints_it(host):
    """Another spelling would be listed and would never match."""
    old = review(host / "home/old")
    (host / "home/link").symlink_to("old")
    (host / "home/other").symlink_to("old/.review")

    for path in (host / "home/link/.review", "home/old/.review", f"{old}/", f"{host}/home/./old/.review", host / "home/other"):
        assert exclude(host, path).returncode != GO_ON, path
        assert not (host / "home" / LIST).exists(), path
    assert exclude(host, old).returncode == GO_ON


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
    assert "`exclude` takes only a `.review`" in rule("Installed files")
    assert "`repository`" in rule("Fetching")
    for name in ("Installed files", "Fetching"):
        assert "only when it exits 0" in rule(name), name
