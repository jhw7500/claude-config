"""install.sh 회귀 테스트 — 임시 HOME 에서만 돈다. 실제 사용자 HOME 을 건드리지 않는다."""
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest


REPO = Path(__file__).parents[1]
INSTALL = REPO / "install.sh"
PRIVATE_FILE = REPO / "scripts" / "lib" / "private-file.sh"


def run_install(
    home: Path,
    umask: str = "022",
    *,
    args: tuple[str, ...] = (),
    path: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, HOME=str(home))
    if path is not None:
        env["PATH"] = path
    if extra_env is not None:
        env.update(extra_env)
    # permissive umask 에서도 결과 mode 가 결정적이어야 한다
    return subprocess.run(
        ["/bin/bash", "-c", f'umask {umask}; exec /bin/bash "$1" "${{@:2}}"',
         "install-test", str(INSTALL), *args],
        env=env, text=True, capture_output=True, check=False,
    )


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def backups(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f"{path.name}.bak.*"))


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    return h


def test_installs_with_deterministic_modes(home: Path) -> None:
    result = run_install(home)

    assert result.returncode == 0, result.stderr
    claude = home / ".claude"
    assert mode_of(claude) == 0o700
    assert mode_of(claude / "CLAUDE.md") == 0o600
    guidance = claude / "global-guidance.md"
    assert mode_of(guidance) == 0o644
    assert not guidance.stat().st_mode & stat.S_IXUSR      # 실행 비트 없음



def test_installs_codex_handoff_resume_with_shared_procedure(home: Path) -> None:
    skills = home / ".codex" / "skills"
    skills.mkdir(parents=True)
    other_skill = home / "other-skill"
    other_skill.mkdir()
    other_link = skills / "other-skill"
    other_link.symlink_to(other_skill)

    for _ in range(2):
        result = run_install(home)
        assert result.returncode == 0, result.stderr

    installed = skills / "handoff-resume"
    assert installed.is_symlink()
    assert installed.resolve() == REPO / "codex-skills" / "handoff-resume"
    assert "name: handoff-resume" in (installed / "SKILL.md").read_text(encoding="utf-8")
    claude_resume = home / ".claude" / "commands" / "resume.md"
    assert (installed / "references" / "resume.md").samefile(claude_resume)
    assert other_link.readlink() == other_skill
    assert not (home / ".claude" / "skills" / "handoff-resume").exists()


@pytest.mark.parametrize("symlink", [False, True], ids=["directory", "symlink"])
def test_codex_handoff_resume_preserves_existing_skill(home: Path, symlink: bool) -> None:
    link = home / ".codex" / "skills" / "handoff-resume"
    link.parent.mkdir(parents=True)
    existing = home / "my-handoff-skill" if symlink else link
    existing.mkdir()
    (existing / "SKILL.md").write_text("Custom handoff instructions\n", encoding="utf-8")
    if symlink:
        link.symlink_to(existing)

    result = run_install(home)

    assert result.returncode != 0
    assert "Codex handoff-resume 링크 설치 실패" in result.stderr
    assert link.is_symlink() == symlink
    assert (link / "SKILL.md").read_text(encoding="utf-8") == "Custom handoff instructions\n"


def test_fresh_install_creates_private_settings_with_all_non_notion_hooks(home: Path) -> None:
    settings = home / ".claude" / "settings.json"
    assert not settings.exists()

    result = run_install(home)

    assert result.returncode == 0, result.stderr
    assert settings.is_file(), result.stdout
    assert mode_of(settings) == 0o600
    # The three dedicated transactions record the configuration before each merge.
    assert len(backups(settings)) == 3
    assert mode_of(backups(settings)[0]) == 0o600

    data = json.loads(settings.read_text(encoding="utf-8"))
    wired = [
        (event, hook["command"])
        for event, groups in data["hooks"].items()
        for group in groups
        for hook in group["hooks"]
    ]
    expected = {
        ("UserPromptSubmit", "python3 $HOME/.claude/scripts/timestamp-hook.py prompt"),
        ("Stop", "python3 $HOME/.claude/scripts/timestamp-hook.py stop"),
        ("Stop", "python3 $HOME/.claude/scripts/stop-text-required.py"),
        ("UserPromptSubmit", "python3 $HOME/.claude/hooks/general-continuation-hook.py"),
        ("UserPromptSubmit", "python3 $HOME/.claude/hooks/delegate-nudge-hook.py"),
        ("PreToolUse", "python3 $HOME/.claude/hooks/agent-name-delivery-hook.py"),
        ("PreToolUse", "python3 $HOME/.claude/hooks/verification-command-hygiene-hook.py"),
        ("UserPromptSubmit", "python3 $HOME/.claude/hooks/handoff-checkpoint-hook.py"),
            ("PostToolUse", "python3 $HOME/.claude/hooks/control-char-guard-hook.py"),
            ("PreToolUse", "$HOME/.claude/hooks/task-nudge.sh"),
            (
                "PreToolUse",
                "/usr/bin/python3 $HOME/.local/share/claude-config/"
                "pre_pr_tribunal/claude_hook.py",
            ),
            (
                "PreToolUse",
                "/usr/bin/python3 $HOME/.local/share/claude-config/"
                "commit_gate/claude_hook.py",
            ),
            (
                "UserPromptSubmit",
                "/usr/bin/python3 $HOME/.local/share/claude-config/"
                "pre_pr_tribunal/prompt_hook.py claude",
            ),
            ("PreCompact", "$HOME/.claude/hooks/precompact-handoff.sh"),
            ("SessionStart", "python3 $HOME/.claude/scripts/skill-review-status.py notice"),
        }
    assert len(wired) == 15
    assert set(wired) == expected

    hygiene_groups = [
        group
        for group in data["hooks"]["PreToolUse"]
        if group["hooks"][0]["command"]
        == "python3 $HOME/.claude/hooks/verification-command-hygiene-hook.py"
    ]
    assert len(hygiene_groups) == 1
    assert hygiene_groups[0]["matcher"] == "Bash"

    # A notice about a missed review belongs to a session the user opens, not to /clear or compaction.
    assert [group["matcher"] for group in data["hooks"]["SessionStart"]] == ["startup|resume"]
    assert (home / ".claude" / "scripts" / "skill-review-status.py").resolve() == (
        REPO / "scripts" / "skill-review-status.py")


def test_identical_rerun_adds_no_backup(home: Path) -> None:
    run_install(home)
    claude_md = home / ".claude" / "CLAUDE.md"
    before = len(backups(claude_md))

    run_install(home)

    assert len(backups(claude_md)) == before


def test_existing_settings_change_keeps_distinct_private_backups(home: Path) -> None:
    claude = home / ".claude"
    claude.mkdir()
    settings = claude / "settings.json"
    settings.write_text(json.dumps({"hooks": {}}) + "\n", encoding="utf-8")
    settings.chmod(0o744)                                   # 이슈 #50 이 보고한 실제 조건

    result = run_install(home)                              # 네 installer-owned merge 발생
    assert result.returncode == 0, result.stderr

    saved = backups(settings)
    assert len(saved) == 4
    assert all(mode_of(path) == 0o600 for path in saved)
    assert mode_of(settings) == 0o600

    result = run_install(home)                              # 이제 변경 없음
    assert result.returncode == 0, result.stderr
    assert len(backups(settings)) == 4


def test_hook_wiring_stays_idempotent(home: Path) -> None:
    result = run_install(home)
    assert result.returncode == 0, result.stderr
    settings = home / ".claude" / "settings.json"

    def entry_count() -> int:
        data = json.loads(settings.read_text(encoding="utf-8"))
        return sum(len(g.get("hooks", [])) for gs in data["hooks"].values() for g in gs)

    first = entry_count()
    result = run_install(home)
    assert result.returncode == 0, result.stderr

    assert entry_count() == first
    assert first > 0


def test_install_removes_retired_noisy_hooks_and_keeps_unrelated_settings(home: Path) -> None:
    claude = home / ".claude"
    claude.mkdir()
    settings = claude / "settings.json"
    hooks_dir = "python3 $HOME/.claude/hooks"
    unrelated = "python3 /opt/user/custom-hook.py"
    settings.write_text(json.dumps({
        "env": {"OMC_SKIP_HOOKS": "user-value", "KEEP": "1"},
        "hooks": {
            "PreToolUse": [
                {"matcher": "Agent|Bash", "hooks": [
                    {"type": "command", "command": f"{hooks_dir}/bg-task-progress-hook.py"}]},
                {"matcher": "Bash", "hooks": [{"type": "command", "command": unrelated}]},
            ],
            "PostToolUse": [
                {"matcher": "Agent|Bash", "hooks": [
                    {"type": "command", "command": f"python3 {home}/.claude/hooks/bg-task-progress-hook.py"},
                    {"type": "command", "command": unrelated}]},
                {"matcher": "ToolSearch", "hooks": [
                    {"type": "command", "command": f"{hooks_dir}/post-info-tool-continuation-hook.py"}]},
            ],
            "SubagentStop": [
                {"matcher": "*", "hooks": [
                    {"type": "command", "command": f"{hooks_dir}/bg-task-progress-hook.py"}]},
            ],
            "UserPromptSubmit": [
                {"hooks": [{"type": "command", "command": f"{hooks_dir}/notion-continuous-exec-hook.py"}]},
            ],
        },
    }) + "\n", encoding="utf-8")

    result = run_install(home)
    assert result.returncode == 0, result.stderr

    data = json.loads(settings.read_text(encoding="utf-8"))
    commands = [
        h["command"] for gs in data["hooks"].values() for g in gs for h in g["hooks"]
    ]
    for retired in ("bg-task-progress-hook.py", "post-info-tool-continuation-hook.py",
                    "notion-continuous-exec-hook.py"):
        assert not [c for c in commands if retired in c], retired
    assert "SubagentStop" not in data["hooks"]
    assert commands.count(unrelated) == 2
    assert data["env"] == {"OMC_SKIP_HOOKS": "user-value", "KEEP": "1"}

    result = run_install(home)                              # 재실행도 안정적이다
    assert result.returncode == 0, result.stderr
    assert json.loads(settings.read_text(encoding="utf-8")) == data


def test_install_sets_omc_skip_hooks_only_when_absent(home: Path) -> None:
    result = run_install(home)
    assert result.returncode == 0, result.stderr
    data = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert data["env"]["OMC_SKIP_HOOKS"] == "pre-tool-use,post-tool-use,context-guard-stop"


def test_fresh_install_does_not_block_auto_compaction(home: Path, tmp_path: Path) -> None:
    result = run_install(home)
    assert result.returncode == 0, result.stderr
    data = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    commands = [h["command"] for g in data["hooks"]["PreCompact"] for h in g["hooks"]]
    assert len(commands) == 1
    project = tmp_path / "project"                          # HANDOFF 파일이 없는 저장소
    project.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HANDOFF_", "CLAUDE_"))}

    hook = subprocess.run(
        ["/bin/bash", "-c", commands[0]], input='{"trigger":"auto"}',
        env={**env, **data["env"], "HOME": str(home), "CLAUDE_PROJECT_DIR": str(project)},
        text=True, capture_output=True, check=False,
    )

    assert hook.returncode == 0, hook.stderr
    assert "No HANDOFF.md" in hook.stdout                   # 훅이 실제로 판정했다
    assert '"decision"' not in hook.stdout


def test_installed_stop_command_checks_korean_without_duplicate_hooks(home: Path) -> None:
    claude = home / ".claude"
    claude.mkdir()
    settings = claude / "settings.json"
    existing = {"hooks": [{"type": "command", "command": "printf 'keep existing hook'"}]}
    settings.write_text(json.dumps({"hooks": {"Stop": [existing]}}), encoding="utf-8")
    for _ in range(2):
        installed = run_install(home)
        assert installed.returncode == 0, installed.stderr

    groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["Stop"]
    assert existing in groups
    commands = [hook["command"] for group in groups for hook in group["hooks"]]
    command = "python3 $HOME/.claude/scripts/stop-text-required.py"
    assert commands.count(command) == 1
    script = claude / "scripts" / "stop-text-required.py"
    assert script.is_symlink()
    assert script.resolve() == (REPO / "scripts" / "stop-text-required.py").resolve()
    payload = json.dumps({
        "hook_event_name": "Stop",
        "last_assistant_message": (
            "The requested implementation is complete and all regression checks passed. "
            "The updated behavior preserves the existing settings and handles the new cases."
        ),
    })
    env = dict(os.environ, HOME=str(home))
    env.pop("CLAUDE_STOP_KOREAN", None)
    blocked = subprocess.run(
        ["/bin/bash", "-c", command], input=payload,
        env=env, text=True, capture_output=True, check=False,
    )
    assert blocked.returncode == 2
    assert "STOP_HOOK_KOREAN" in blocked.stderr

    opted_out = subprocess.run(
        ["/bin/bash", "-c", command], input=payload,
        env=dict(env, CLAUDE_STOP_KOREAN="0"), text=True, capture_output=True, check=False,
    )
    assert opted_out.returncode == 0
    assert opted_out.stderr == ""


def test_links_are_still_created_except_task_nudge_shim(home: Path) -> None:
    run_install(home)
    claude = home / ".claude"
    launcher = home / ".local" / "bin" / "jhw-control-host"

    shim = claude / "hooks" / "task-nudge.sh"
    assert shim.is_file() and not shim.is_symlink()
    assert shim.read_bytes() == (REPO / "hooks" / "task-nudge.sh").read_bytes()
    assert mode_of(shim) == 0o700
    assert (claude / "scripts" / "hook-selfcheck.py").is_symlink()
    assert (claude / "skills" / "task-observer").is_symlink()
    assert launcher.is_symlink()
    installed = home / ".local" / "lib" / "jhw-control-host" / "jhw-control-host.py"
    assert launcher.resolve() == installed.resolve()
    assert installed.read_bytes() == (REPO / "scripts" / "jhw-control-host.py").read_bytes()
    assert stat.S_IMODE(installed.stat().st_mode) == 0o500
    assert stat.S_IMODE(installed.parent.stat().st_mode) == 0o700
    assert mode_of(home / ".local") == 0o700
    assert mode_of(home / ".local" / "bin") == 0o700
    assert mode_of(home / ".local" / "lib") == 0o700
    assert os.access(launcher, os.X_OK)


def test_codex_metrics_entrypoints_install_and_rerun_safely(home: Path) -> None:
    import sys

    sessions = home / ".codex" / "sessions"
    sessions.mkdir(parents=True)
    result = run_install(home)
    assert result.returncode == 0, result.stderr
    cli = home / ".claude/scripts/codex-delegation-ratio.py"
    primary = home / ".claude/scripts/delegation-ratio.py"
    assert cli.is_symlink()
    assert cli.resolve() == (REPO / "scripts/codex-delegation-ratio.py").resolve()
    assert os.access(cli, os.X_OK)
    before_target = cli.readlink()
    settings = home / ".claude/settings.json"
    before_settings = settings.read_bytes()
    before_backups = backups(settings)
    result = run_install(home)
    assert result.returncode == 0, result.stderr
    assert cli.readlink() == before_target
    assert settings.read_bytes() == before_settings
    assert backups(settings) == before_backups
    env = dict(os.environ, HOME=str(home))
    for argv in ([str(cli), "--overall", "--json"],
                 [sys.executable, str(primary), "--source", "codex", "--overall", "--json"]):
        measured = subprocess.run(argv, env=env, text=True, capture_output=True, check=False)
        assert measured.returncode == 0, measured.stderr
        data = json.loads(measured.stdout)
        assert data["provider"] == "codex"
        assert data["overall"]["main_tool_calls"] == 0


def test_launcher_only_preserves_pinned_tribunal_and_runtime_configs(
    home: Path, tmp_path: Path,
) -> None:
    pinned_skill = tmp_path / "pinned-runtime" / "skills" / "pre-pr-tribunal"
    pinned_skill.mkdir(parents=True)
    claude = home / ".claude"
    codex = home / ".codex"
    (claude / "skills").mkdir(parents=True)
    (codex / "skills").mkdir(parents=True)
    claude_settings = claude / "settings.json"
    codex_hooks = codex / "hooks.json"
    claude_settings.write_bytes(b'{"keep":"claude"}\n')
    codex_hooks.write_bytes(b'{"keep":"codex"}\n')
    tribunal_links = (
        claude / "skills" / "pre-pr-tribunal",
        codex / "skills" / "pre-pr-tribunal",
    )
    for link in tribunal_links:
        link.symlink_to(pinned_skill, target_is_directory=True)

    result = run_install(home, args=("--launcher-only",))

    assert result.returncode == 0, result.stderr
    installed = home / ".local" / "lib" / "jhw-control-host" / "jhw-control-host.py"
    assert installed.read_bytes() == (REPO / "scripts" / "jhw-control-host.py").read_bytes()
    assert mode_of(installed) == 0o500
    assert claude_settings.read_bytes() == b'{"keep":"claude"}\n'
    assert codex_hooks.read_bytes() == b'{"keep":"codex"}\n'
    assert all(link.is_symlink() and link.readlink() == pinned_skill for link in tribunal_links)
    assert not (home / ".local" / "share" / "claude-config").exists()


@pytest.mark.parametrize(
    "args",
    [
        ("--unknown",),
        ("--launcher-only", "extra"),
        ("",),
        ("", "--launcher-only"),
    ],
)
def test_install_rejects_invalid_arguments_before_mutation(
    home: Path, args: tuple[str, ...],
) -> None:
    result = run_install(home, args=args)

    assert result.returncode == 2
    assert "Usage:" in result.stderr
    assert list(home.iterdir()) == []


def test_session_handoff_commands_are_linked_without_touching_unrelated_commands(
    home: Path,
) -> None:
    commands = home / ".claude" / "commands"
    commands.mkdir(parents=True)
    unrelated = commands / "revive.md"
    unrelated.write_text("keep local command\n", encoding="utf-8")

    result = run_install(home)

    assert result.returncode == 0, result.stderr
    for name in ("handoff.md", "resume.md"):
        installed = commands / name
        assert installed.is_symlink()
        assert installed.resolve() == (REPO / "commands" / name).resolve()
    assert unrelated.read_text(encoding="utf-8") == "keep local command\n"
    assert not unrelated.is_symlink()


@pytest.mark.parametrize("name", ["handoff.md", "resume.md"])
def test_session_handoff_command_replacement_preserves_existing_file(
    home: Path, name: str,
) -> None:
    commands = home / ".claude" / "commands"
    commands.mkdir(parents=True)
    installed = commands / name
    installed.write_text(f"legacy {name}\n", encoding="utf-8")

    result = run_install(home)

    assert result.returncode == 0, result.stderr
    assert installed.is_symlink()
    saved = sorted(commands.glob(f"{name}.replaced.*"))
    assert len(saved) == 1
    assert saved[0].read_text(encoding="utf-8") == f"legacy {name}\n"


def test_session_handoff_command_rerun_adds_no_replacement_backup(home: Path) -> None:
    commands = home / ".claude" / "commands"
    commands.mkdir(parents=True)
    installed = commands / "resume.md"
    installed.write_text("legacy resume\n", encoding="utf-8")

    first = run_install(home)
    assert first.returncode == 0, first.stderr
    saved_after_first = sorted(commands.glob("resume.md.replaced.*"))
    second = run_install(home)

    assert second.returncode == 0, second.stderr
    assert sorted(commands.glob("resume.md.replaced.*")) == saved_after_first
    assert len(saved_after_first) == 1


def test_launcher_install_never_executes_leading_path_canaries(home: Path, tmp_path: Path) -> None:
    """Restoring ambient command lookup would execute one of these fakes."""
    poison = tmp_path / "poison-bin"
    poison.mkdir()
    canary_log = tmp_path / "path-canary.log"
    real_tools = {
        "basename": "/usr/bin/basename",
        "chmod": "/usr/bin/chmod",
        "cp": "/usr/bin/cp",
        "date": "/usr/bin/date",
        "dirname": "/usr/bin/dirname",
        "grep": "/usr/bin/grep",
        "install": "/usr/bin/install",
        "ln": "/usr/bin/ln",
        "mkdir": "/usr/bin/mkdir",
        "mktemp": "/usr/bin/mktemp",
        "mv": "/usr/bin/mv",
        "python3": "/usr/bin/python3",
        "rm": "/usr/bin/rm",
    }
    for name, real_tool in real_tools.items():
        fake = poison / name
        fake.write_text(
            "#!/bin/sh\n"
            'printf "%s\\n" "${0##*/}" >> "$PATH_CANARY_LOG"\n'
            f'exec "{real_tool}" "$@"\n',
            encoding="utf-8",
        )
        fake.chmod(0o755)

    result = run_install(
        home,
        path=f"{poison}{os.pathsep}{os.environ['PATH']}",
        extra_env={"PATH_CANARY_LOG": str(canary_log)},
    )

    assert result.returncode == 0, result.stderr
    assert not canary_log.exists(), canary_log.read_text(encoding="utf-8")
    installed = home / ".local" / "lib" / "jhw-control-host" / "jhw-control-host.py"
    assert installed.read_bytes() == (REPO / "scripts" / "jhw-control-host.py").read_bytes()


@pytest.mark.parametrize("entry_kind", ["executable", "symlink"])
def test_launcher_install_never_executes_user_local_path_canaries(
    home: Path, tmp_path: Path, entry_kind: str,
) -> None:
    """The user-local tool directory must remain data, not installer PATH."""
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True, mode=0o700)
    local_bin.chmod(0o700)
    canary_log = tmp_path / "path-canary.log"
    names = ("rtk", "install", "mv", "ln", "python3", "basename")

    if entry_kind == "executable":
        delegator_dir = local_bin
    else:
        delegator_dir = tmp_path / "delegators"
        delegator_dir.mkdir()

    for name in names:
        delegator = delegator_dir / name
        real_tool = Path("/usr/bin") / name
        body = (
            "#!/bin/sh\n"
            'printf "%s\\n" "${0##*/}" >> "$PATH_CANARY_LOG"\n'
        )
        if name == "rtk":
            body += "exit 97\n"
        else:
            body += f'exec "{real_tool}" "$@"\n'
        delegator.write_text(body, encoding="utf-8")
        delegator.chmod(0o755)
        if entry_kind == "symlink":
            (local_bin / name).symlink_to(delegator)

    result = run_install(
        home,
        path="/usr/bin:/bin",
        extra_env={"PATH_CANARY_LOG": str(canary_log)},
    )

    assert result.returncode == 0, result.stderr
    assert "@RTK.md" in (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert not canary_log.exists()
    installed = home / ".local" / "lib" / "jhw-control-host" / "jhw-control-host.py"
    assert installed.read_bytes() == (REPO / "scripts" / "jhw-control-host.py").read_bytes()


def test_trusted_command_path_rejects_another_principals_writable_directory(tmp_path: Path) -> None:
    """Removing command-PATH validation would permit an attacker-owned tool."""
    safe = tmp_path / "safe-bin"
    safe.mkdir(mode=0o700)
    safe.chmod(0o700)
    unsafe = tmp_path / "unsafe-bin"
    unsafe.mkdir(mode=0o777)
    unsafe.chmod(0o777)

    def check(path: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "/bin/bash",
                "-c",
                '. "$1"\nassert_trusted_command_path "$2"',
                "command-path-test",
                str(PRIVATE_FILE),
                str(path),
            ],
            text=True,
            capture_output=True,
            check=False,
        )

    assert check(safe).returncode == 0
    assert check(unsafe).returncode != 0
    sticky = Path("/tmp")
    sticky_mode = sticky.stat().st_mode
    if sticky.stat().st_uid == 0 and sticky_mode & stat.S_IWOTH and sticky_mode & stat.S_ISVTX:
        assert check(sticky).returncode != 0


@pytest.mark.parametrize("unsafe", ["writable-local", "unsafe-symlink-target"])
@pytest.mark.parametrize("args", [(), ("--launcher-only",)])
def test_launcher_install_rejects_unsafe_path_ancestors(
    home: Path, unsafe: str, args: tuple[str, ...],
) -> None:
    local = home / ".local"
    if unsafe == "writable-local":
        local.mkdir(mode=0o777)
        local.chmod(0o777)
    else:
        target = home.parent / "shared-local"
        target.mkdir(mode=0o777)
        target.chmod(0o777)
        local.symlink_to(target, target_is_directory=True)

    result = run_install(home, args=args)

    assert result.returncode != 0
    assert "launcher 설치 경로가 안전하지 않다" in result.stderr
    assert not (home / ".local" / "lib" / "jhw-control-host" / "jhw-control-host.py").exists()


@pytest.mark.parametrize("args", [(), ("--launcher-only",)])
def test_launcher_install_rejects_symlink_to_directory_target(
    home: Path, args: tuple[str, ...],
) -> None:
    launcher_dir = home / ".local" / "lib" / "jhw-control-host"
    launcher_dir.mkdir(parents=True)
    directory_target = launcher_dir / "unexpected-directory"
    directory_target.mkdir()
    launcher = launcher_dir / "jhw-control-host.py"
    launcher.symlink_to(directory_target, target_is_directory=True)

    result = run_install(home, args=args)

    assert result.returncode != 0
    assert "launcher 설치 대상이 디렉터리다" in result.stderr
    assert launcher.is_symlink()
    assert list(directory_target.iterdir()) == []


def test_launcher_install_backs_up_existing_file_once_and_is_idempotent(home: Path) -> None:
    binary_dir = home / ".local" / "bin"
    binary_dir.mkdir(parents=True)
    launcher = binary_dir / "jhw-control-host"
    launcher.write_text("legacy launcher\n", encoding="utf-8")

    first = run_install(home)

    assert first.returncode == 0, first.stderr
    assert launcher.is_symlink()
    backups_after_first = sorted(binary_dir.glob("jhw-control-host.replaced.*"))
    assert len(backups_after_first) == 1
    assert backups_after_first[0].read_text(encoding="utf-8") == "legacy launcher\n"

    second = run_install(home)

    assert second.returncode == 0, second.stderr
    assert launcher.is_symlink()
    assert sorted(binary_dir.glob("jhw-control-host.replaced.*")) == backups_after_first


def test_empty_omc_skip_hooks_is_documented_and_kept_by_install(home: Path) -> None:
    claude = home / ".claude"
    claude.mkdir()
    settings = claude / "settings.json"
    settings.write_text(json.dumps({"env": {"OMC_SKIP_HOOKS": ""}}), encoding="utf-8")
    for _ in range(2):
        result = run_install(home)
        assert result.returncode == 0, result.stderr
        assert json.loads(settings.read_text(encoding="utf-8"))["env"]["OMC_SKIP_HOOKS"] == ""
    for readme in (REPO / "README.md", REPO / "hooks" / "README.md"):
        body = readme.read_text(encoding="utf-8")
        assert '`"OMC_SKIP_HOOKS": ""`' in body
        assert "ultragoal deny" in body and "<remember>" in body
        assert "`pre-tool-use,post-tool-use,context-guard-stop`" in body
