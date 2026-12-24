"""scripts/win-ps — Windows PC에서 PowerShell을 실행하는 도구.

가짜 ssh로 서버 쪽 동작을 확인한다. PowerShell이 해석하는 부분은 WIN_PS_LIVE=1일 때만
실제 winpc 별칭으로 확인한다.
"""
import base64
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parents[1]
WIN_PS = REPO / "scripts" / "win-ps"

FAKE_SSH = r"""#!/bin/bash
# 인자와 표준 입력을 기록하고, 접속된 것으로 설정됐으면 ssh처럼 LocalCommand를 실행한다.
printf '%s\n' "$@" > "$FAKE_DIR/args"
if [ "${FAKE_CONNECT-1}" = 1 ]; then
  for argument in "$@"; do
    case "$argument" in LocalCommand=*) bash -c "$(printf %s "${argument#LocalCommand=}" | sed 's/%%/%/g')" ;; esac
  done
fi
cat > "$FAKE_DIR/stdin"
printf '%s' "${FAKE_STDOUT-}"
if [ -n "${FAKE_SLEEP-}" ]; then echo $$ > "$FAKE_DIR/pid"; exec sleep "$FAKE_SLEEP"; fi
exit "${FAKE_EXIT-0}"
"""


@pytest.fixture
def fake(tmp_path):
    binary = tmp_path / "bin" / "ssh"
    binary.parent.mkdir()
    binary.write_text(FAKE_SSH, encoding="utf-8")
    binary.chmod(0o755)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    env = dict(
        os.environ,
        PATH=f"{binary.parent}:{os.environ['PATH']}",
        FAKE_DIR=str(tmp_path),
        TMPDIR=str(scratch),
    )
    return tmp_path, env, scratch


def run(env, *args, script=b"", **extra):
    return subprocess.run(
        [str(WIN_PS), *map(str, args)],
        input=script,
        capture_output=True,
        check=False,
        env={**env, **{key: str(value) for key, value in extra.items()}},
        timeout=30,
    )


def sent_bootstrap(directory):
    command = (directory / "args").read_text(encoding="utf-8").splitlines()[-1]
    return base64.b64decode(command.rsplit(" ", 1)[1]).decode("utf-16le")


@pytest.mark.parametrize("arguments", [(), ("-",)])
def test_script_on_stdin_is_sent_unchanged(fake, arguments):
    directory, env, scratch = fake
    script = "Write-Output '한글'\r\n".encode()

    result = run(env, *arguments, script=script, FAKE_STDOUT="결과\r\n")

    assert (result.returncode, result.stderr) == (0, b"")
    assert result.stdout == "결과\r\n".encode()
    assert (directory / "stdin").read_bytes() == script
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("arguments", [(), ("-",)])
def test_stdin_continues_where_the_caller_stopped_reading(fake, arguments):
    """경로 /dev/stdin으로 다시 열면 호출한 쪽이 이미 읽은 줄까지 PC로 간다."""
    directory, env, _ = fake
    script = directory / "script"
    script.write_bytes(b"already read\nWrite-Output wanted\n")
    with script.open("rb") as source:
        os.lseek(source.fileno(), len(b"already read\n"), os.SEEK_SET)
        subprocess.run([str(WIN_PS), *arguments], stdin=source, check=True, env=env, timeout=30)
    assert (directory / "stdin").read_bytes() == b"Write-Output wanted\n"


def test_script_file_is_sent_unchanged(fake):
    directory, env, _ = fake
    path = directory / "점검 스크립트.ps1"
    path.write_bytes("Write-Output '한글'\n".encode())

    assert run(env, path).returncode == 0
    assert (directory / "stdin").read_bytes() == path.read_bytes()


def test_alias_and_noninteractive_options(fake):
    directory, env, _ = fake
    run(env, script=b"1")
    args = (directory / "args").read_text(encoding="utf-8").splitlines()

    assert args[-2] == "winpc"
    assert "BatchMode=yes" in args
    assert args[-1].startswith("powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand ")


@pytest.mark.parametrize("size", [0, 1, 4096, 100_000])
def test_byte_count_travels_with_the_command(fake, size):
    """Windows sshd는 약 4KB가 넘는 입력의 EOF를 전달하지 않아, 길이를 모르면 원격이 멈춘다."""
    directory, env, _ = fake
    script = ("가" * (size // 3) + "a" * (size % 3)).encode()
    assert len(script) == size

    assert run(env, script=script).returncode == 0
    assert f"Read-WinPsInput {size}\n" in sent_bootstrap(directory)
    # cmd.exe 명령 줄 한도(8,191자) 안에 남아야 한다.
    assert len((directory / "args").read_text(encoding="utf-8").splitlines()[-1]) < 8000


def test_too_long_script_is_refused_before_connecting(fake):
    directory, env, scratch = fake
    result = run(env, script=b"a" * 100_001)

    assert result.returncode == 2
    assert "100001" in result.stderr.decode() and "100000" in result.stderr.decode()
    assert not (directory / "args").exists()
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("code", [1, 7, 254])
def test_remote_exit_code_is_returned(fake, code):
    result = run(fake[1], script=b"1", FAKE_EXIT=code)
    assert (result.returncode, result.stderr) == (code, b"")


def test_connection_failure_is_told_apart(fake):
    result = run(fake[1], script=b"1", FAKE_CONNECT=0, FAKE_EXIT=255)
    assert result.returncode == 255
    assert "winpc에 접속하지 못했습니다" in result.stderr.decode()
    assert "실행하지 않았습니다" in result.stderr.decode()


def test_255_after_connecting_is_not_called_a_connection_failure(fake):
    result = run(fake[1], script=b"1", FAKE_EXIT=255)
    assert result.returncode == 255
    assert "접속하지 못했습니다" not in result.stderr.decode()
    assert "255" in result.stderr.decode()


@pytest.mark.parametrize("code", [0, 7])
def test_missing_mark_does_not_hide_that_the_script_ran(fake, code):
    """ssh는 LocalCommand가 실패해도 원격 명령을 실행한다. 접속 실패일 때만 255로 끝난다."""
    result = run(fake[1], script=b"1", FAKE_CONNECT=0, FAKE_EXIT=code)
    assert (result.returncode, result.stderr) == (code, b"")


def test_connection_mark_survives_a_percent_sign_in_tmpdir(fake):
    """ssh는 LocalCommand의 %를 토큰으로 읽는다."""
    directory, env, _ = fake
    odd = directory / "odd %h dir"
    odd.mkdir()
    result = run({**env, "TMPDIR": str(odd)}, script=b"1", FAKE_EXIT=7)
    assert (result.returncode, result.stderr) == (7, b"")
    assert "%%h" in (directory / "args").read_text(encoding="utf-8")


@pytest.mark.parametrize("arguments", [("없는-파일.ps1",), ("a", "b"), ("--unknown",)])
def test_bad_arguments_do_not_connect(fake, arguments):
    directory, env, _ = fake
    result = run(env, *arguments)
    assert result.returncode == 2
    assert result.stderr
    assert not (directory / "args").exists()


def test_stopping_warns_that_the_pc_may_still_be_working(fake):
    directory, env, scratch = fake
    process = subprocess.Popen(
        [str(WIN_PS)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**env, "FAKE_SLEEP": "30"},
    )
    pid_file = directory / "pid"
    deadline = time.monotonic() + 10
    while not (pid_file.exists() and pid_file.read_text().strip()):
        assert time.monotonic() < deadline
        time.sleep(0.02)

    process.send_signal(signal.SIGTERM)
    _, stderr = process.communicate(timeout=10)

    assert process.returncode == 143
    assert "PC" in stderr.decode() and "계속" in stderr.decode()
    assert list(scratch.iterdir()) == []
    with pytest.raises(ProcessLookupError):
        for _ in range(200):
            os.kill(int(pid_file.read_text()), 0)
            time.sleep(0.02)


def test_full_install_twice_leaves_the_same_command_and_guidance(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / ".bashrc").touch()
    command = home / ".claude" / "scripts" / "win-ps"
    documents = [home / ".claude" / "global-guidance.md", home / ".codex" / "AGENTS.md"]

    def install():
        result = subprocess.run(
            ["/bin/bash", str(REPO / "install.sh")],
            capture_output=True,
            check=False,
            env={"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            timeout=60,
        )
        assert result.returncode == 0, result.stderr.decode()
        return (
            os.readlink(command),
            sorted(path.name for path in command.parent.iterdir()),
            [document.read_bytes() for document in documents],
        )

    first = install()
    assert first[0] == str(WIN_PS)
    assert os.access(command, os.X_OK)
    sections = [
        raw.decode().split("## Windows PC checks", 1)[1].split("<!--", 1)[0].strip()
        for raw in first[2]
    ]
    assert sections[0] == sections[1]
    assert (home / ".claude" / "guidance" / "windows-pc.md").is_file()
    assert install() == first


def test_guidance_probe_finds_other_sessions_and_not_itself(tmp_path):
    guide = (REPO / "claude-md/guidance/windows-pc.md").read_text(encoding="utf-8")
    probe = re.search(r"^pgrep .*$", guide, re.M)[0]
    other = tmp_path / "ssh"
    other.write_text("#!/bin/bash\nread -r _\n", encoding="utf-8")
    other.chmod(0o755)
    session = subprocess.Popen([str(other), "-T", "winpc", "powershell.exe"], stdin=subprocess.PIPE)
    try:
        name = Path(f"/proc/{session.pid}/comm")
        deadline = time.monotonic() + 10
        while name.read_text() != "ssh\n":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        found = subprocess.run(
            ["/bin/bash", "-c", f"{probe}\ntrue"], capture_output=True, check=False, text=True, timeout=30
        ).stdout.splitlines()
    finally:
        session.communicate(timeout=10)
    assert [line for line in found if line.split()[0] == str(session.pid)]
    assert not [line for line in found if "pgrep" in line]


def words(path):
    return " ".join((REPO / path).read_text(encoding="utf-8").split())


def test_guidance_keeps_the_three_steps_and_the_measured_limits():
    core = words("claude-md/global-guidance.md").split("## Windows PC checks", 1)[1]
    rule = words("claude-md/guidance/windows-pc.md")
    assert "`~/.claude/guidance/windows-pc.md`" in core and "`~/.claude/scripts/win-ps`" in core
    assert "read files, devices and logs at once" in core
    assert "Ask in the conversation before you install, change a setting, write or delete a file, restart, end a program" in core
    assert "unless the request already names that exact action and target" in core
    assert "Ask every single time before flashing a board image or writing an eFuse." in core
    assert "Both rules also hold in an unattended run" in core
    assert "uses the COM port or `uuu`, stop and report" in core
    assert "Ignore this section on a host without `win-ps` or the SSH alias `winpc`" in core

    assert "Ask first, also in an unattended run, unless the user's request already names that exact action" in rule
    assert "The request itself, an earlier yes or an unattended run does not count" in rule
    assert "-EncodedCommand" in rule and "$_.ProcessId -ne $PID" in rule
    assert "nothing technical enforces this table" in rule
    assert "A request that leaves a choice open" in rule
    assert "Do not open a port just to test it" in rule
    assert "does not stop the program on the PC" in rule
    assert "Ending it needs the question in the table, even if your own call started it" in rule
    assert "without a question" not in rule
    assert "sandbox" in rule and "do not add a rule that always allows it" in rule
    limit = int(re.search(r"^MAX_BYTES=(\d+)$", WIN_PS.read_text(encoding="utf-8"), re.M)[1])
    assert f"up to {limit:,} bytes" in rule


live = pytest.mark.skipif(
    os.environ.get("WIN_PS_LIVE") != "1", reason="WIN_PS_LIVE=1일 때만 실제 PC에 접속한다"
)


def run_live(script):
    result = subprocess.run(
        [str(WIN_PS)], input=script.encode(), capture_output=True, check=False, timeout=30
    )
    return result.returncode, result.stdout.decode().replace("\r\n", "\n"), result.stderr.decode()


@live
@pytest.mark.parametrize(
    ("script", "code", "stdout"),
    [
        ("Write-Output '한글 ✓'", 0, "한글 ✓\n"),
        ("", 0, ""),
        ("Write-Output a; exit 7", 7, "a\n"),
        ("exit 255", 255, ""),
        ("cmd /c exit 3", 3, ""),
        ("cmd /c exit 256", 1, ""),
        ("cmd /c exit 3; cmd /c exit 0", 0, ""),
        ("Get-Item C:\\no-such; Write-Output after", 1, "after\n"),
        ("Get-Item C:\\no-such -ErrorAction SilentlyContinue; Write-Output after", 0, "after\n"),
        ("Get-Item C:\\no-such; exit 0", 0, ""),
        ("no-such-command-xyz; Write-Output x", 1, ""),
        ("Write-Output b; throw '이유'", 1, "b\n"),
        ("if ( {", 1, ""),
        ("$n++; $i++; $s++; $b++; Write-Output \"$n $i $s $b\"", 0, "1 1 1 1\n"),
        ("Write-Host '호스트'; Write-Output 끝", 0, "호스트\n끝\n"),
        ("\ufeffWrite-Output bom", 0, "bom\n"),
        ("Get-Item C:\\no-such; Write-Output x; continue; Write-Output y", 1, "x\n"),
        ("1, 2 | ForEach-Object { Get-Item C:\\no-such; break }", 1, ""),
        ("cmd /c exit 3; continue", 3, ""),
        ("foreach ($k in 1, 2, 3) { if ($k -eq 2) { continue }; Write-Output $k }", 0, "1\n3\n"),
    ],
)
def test_live_output_and_exit_code(script, code, stdout):
    actual_code, actual_stdout, stderr = run_live(script)
    assert (actual_code, actual_stdout) == (code, stdout), stderr
    assert "CLIXML" not in stderr


@live
@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("Write-Warning '경고 문구'", "경고 문구"),
        ("Write-Verbose '상세 문구' -Verbose", "상세 문구"),
        ("cmd /c 'echo 오류 문구 1>&2'", "오류 문구"),
        ("Get-Item 'C:\\없는 경로'", "C:\\없는 경로"),
    ],
)
def test_live_messages_are_readable(script, message):
    _, stdout, stderr = run_live(script)
    assert message in stderr
    assert message not in stdout
    assert "CLIXML" not in stderr


@live
@pytest.mark.parametrize("size", [3_600, 11_000, 60_000, 99_000])
def test_live_long_scripts_finish(size):
    line = "# 가나다라마바사아자차\n"
    script = line * (size // len(line.encode())) + "if ($true) {\n  Write-Output '끝'\n}\nexit 7\n"
    assert run_live(script) == (7, "끝\n", "")


@live
def test_live_truncated_script_is_not_run(fake):
    """전송이 끊겨 앞부분만 도착한 스크립트를 실행하면 의도와 다른 일이 일어날 수 있다."""
    directory, env, _ = fake
    script = b"Write-Output ran\n# the rest never arrives\n"
    run(env, script=script)
    command = (directory / "args").read_text(encoding="utf-8").splitlines()[-1]
    result = subprocess.run(
        ["ssh", "-T", "-o", "BatchMode=yes", "winpc", command],
        input=script[:17], capture_output=True, check=False, timeout=30,
    )
    assert (result.returncode, result.stdout) == (1, b"")
    assert b"not run" in result.stderr
