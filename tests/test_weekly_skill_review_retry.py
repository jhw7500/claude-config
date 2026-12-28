"""A weekly review that does not finish is retried when that can help, and is otherwise reported."""

from datetime import datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

import pytest

SCRIPTS = Path(__file__).parents[1] / "scripts"
SEOUL = ZoneInfo("Asia/Seoul")
BUSY = 75

# The fake CLI takes one step of the plan per call, so a test can say what each attempt does.
FAKE_CLI = """#!{python}
import json, os, signal, subprocess, sys, time
from pathlib import Path
base = Path({base!r})
calls = base / "calls"
number = len(calls.read_text().splitlines()) if calls.exists() else 0
step = json.loads((base / "plan.json").read_text())[number]
with calls.open("a") as stream:
    stream.write(str(os.getpid()) + "\\n")
if step.get("daemon"):
    child = subprocess.Popen(["sleep", "60"], start_new_session=True, close_fds=False)
    (base / "daemon").write_text(str(child.pid))
if step.get("block"):
    limit = time.monotonic() + 120  # a test run that is killed releases nothing
    while not (base / "release").exists() and time.monotonic() < limit:
        time.sleep(0.02)
print(step.get("text", ""), flush=True)
if step.get("signal"):
    os.kill(os.getpid(), step["signal"])
if step.get("report"):
    prompt = sys.argv[sys.argv.index("-p") + 1]
    output = Path(prompt.split("이번 산출물 경로: ", 1)[1].splitlines()[0])
    output.mkdir(exist_ok=True)
    (output / "REVIEW.md").write_text("Reviewed every source.\\n")
sys.exit(step.get("exit", 0))
"""

DONE = {"report": True}
CUT = {"signal": int(signal.SIGTERM)}


class Review:
    def __init__(self, root):
        self.root = root
        scripts = root / "repo" / "scripts"
        scripts.mkdir(parents=True)
        for source in SCRIPTS.glob("*skill-review*"):
            if source.is_file():
                shutil.copy2(source, scripts / source.name)
        self.launcher = scripts / "weekly-skill-review.sh"
        self.status = scripts / "skill-review-status.py"
        self.anchor = root / "repo" / "skill-observations" / "wlan"
        self.anchor.mkdir(parents=True)
        (self.anchor / "log.md").write_text("### Observation 1: pending\n**Status:** OPEN\n")
        self.home = root / "home"
        cli = self.home / ".local" / "bin" / "claude"
        cli.parent.mkdir(parents=True)
        cli.write_text(FAKE_CLI.format(python=sys.executable, base=str(root)))
        cli.chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.home), TZ="Asia/Seoul")
        self.state = self.home / ".claude" / "logs" / "weekly-skill-review.state.json"
        self.log = self.home / ".claude" / "logs" / "weekly-skill-review.log"

    def plan(self, *steps):
        (self.root / "plan.json").write_text(json.dumps(steps))

    @property
    def calls(self):
        path = self.root / "calls"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def command(self, *mode, anchor=None):
        return ["bash", str(self.launcher), *mode, str(anchor or self.anchor)]

    def run(self, *mode, anchor=None):
        return subprocess.run(self.command(*mode, anchor=anchor), env=self.env,
                              capture_output=True, text=True, timeout=60).returncode

    def start(self):
        process = subprocess.Popen(self.command(), env=self.env, start_new_session=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.wait(lambda: self.calls == 1)
        return process

    @staticmethod
    def wait(condition):
        deadline = time.monotonic() + 20
        while not condition():
            assert time.monotonic() < deadline, "condition not reached"
            time.sleep(0.02)

    def release(self):
        (self.root / "release").touch()

    def due_at(self, moment):
        """Move the planned retry, as if time had passed."""
        state = json.loads(self.state.read_text())
        state["next"] = moment.timestamp()
        self.state.write_text(json.dumps(state))

    def notice(self):
        result = subprocess.run([sys.executable, str(self.status), "notice"], env=self.env,
                                input='{"hook_event_name": "SessionStart"}',
                                capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)["systemMessage"] if result.stdout.strip() else ""


@pytest.fixture
def review(tmp_path):
    made = Review(tmp_path)
    yield made
    made.release()  # a test that failed must not leave its blocked review waiting


def past():
    return datetime.now(SEOUL) - timedelta(minutes=1)


def today():
    return datetime.now(SEOUL).strftime("%Y-%m-%d")


def test_success_leaves_no_state_and_no_notice(review):
    review.plan(DONE)
    assert review.run() == 0
    assert review.notice() == ""
    assert not review.state.exists()
    assert review.run("retry") == 0
    assert review.calls == 1


def test_run_cut_by_a_signal_is_retried_and_then_forgotten(review):
    review.plan(CUT, DONE)
    assert review.run() == 143
    assert review.notice() == ""
    review.due_at(past())
    assert review.run("retry") == 0
    assert review.calls == 2
    assert not review.state.exists()
    assert review.notice() == ""


def test_retry_does_not_start_right_after_the_cut(review):
    # Whatever ended Claude, such as a deployment, may still be working.
    review.plan(CUT, DONE)
    assert review.run() == 143
    assert review.run("retry") == 0
    assert review.calls == 1


def test_retries_stop_at_three_attempts_and_the_failure_is_shown(review):
    review.plan(CUT, CUT, CUT, DONE)
    assert review.run() == 143
    for _ in range(2):
        assert review.notice() == ""
        review.due_at(past())
        assert review.run("retry") == 143
    assert review.calls == 3
    notice = review.notice()
    assert today() in notice
    assert "143" in notice
    assert review.run("retry") == 0
    assert review.calls == 3


def test_limit_is_not_retried_before_it_resets(review):
    reset = (datetime.now(SEOUL) + timedelta(days=4)).replace(hour=14, minute=0, second=0, microsecond=0)
    when = f"{reset:%b} {reset.day}, 2pm (Asia/Seoul)"
    review.plan({"exit": 1, "text": f"You've hit your Fable limit · resets {when}. Switch to another model."}, DONE)
    assert review.run() == 1
    assert json.loads(review.state.read_text())["next"] == reset.timestamp()
    assert review.run("retry") == 0
    assert review.calls == 1
    review.due_at(past())
    assert review.run("retry") == 0
    assert review.calls == 2
    assert not review.state.exists()


def test_limit_without_a_reset_time_is_reported_and_not_retried(review):
    review.plan({"exit": 1, "text": "You've hit your monthly spend limit."}, DONE)
    assert review.run() == 1
    assert "한도" in review.notice()
    assert review.run("retry") == 0
    assert review.calls == 1


def test_exit_zero_without_a_report_is_a_failure(review):
    review.plan({"exit": 0, "text": "Every tool call was blocked."}, DONE)
    assert review.run() != 0
    notice = review.notice()
    assert today() in notice
    assert "보고서" in notice
    assert review.run("retry") == 0
    assert review.calls == 1


def test_old_limit_text_in_the_log_does_not_explain_a_new_failure(review):
    review.log.parent.mkdir(parents=True)
    review.log.write_text("You've hit your Fable limit · resets 2pm (Asia/Seoul).\n")
    review.plan({"exit": 1, "text": "Your organization has disabled access."}, DONE)
    assert review.run() == 1
    notice = review.notice()
    assert "한도" not in notice
    assert "종료 코드 1" in notice


def test_failure_stays_visible_until_a_later_review_succeeds(review):
    review.plan({"exit": 1}, CUT, DONE)
    assert review.run() == 1
    shown = review.notice()
    assert "종료 코드 1" in shown
    assert review.run() == 143
    assert review.notice() == shown
    review.due_at(past())
    assert review.run("retry") == 0
    assert review.notice() == ""


@pytest.mark.parametrize("anchor", ["missing", "without-log"])
def test_stop_before_the_model_starts_is_reported(review, anchor):
    review.plan(DONE)
    path = review.root / anchor
    if anchor == "without-log":
        path.mkdir()
    assert review.run(anchor=path) == 1
    assert review.calls == 0
    assert today() in review.notice()


def test_run_that_vanished_without_a_record_is_retried(review):
    review.plan({"block": True}, DONE)
    process = review.start()
    os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    assert review.run("retry") == 0
    assert review.calls == 2
    assert not review.state.exists()


def test_launcher_told_to_stop_records_a_cut_run(review):
    review.plan({"block": True, **DONE}, DONE)
    process = review.start()
    os.kill(process.pid, signal.SIGTERM)
    review.release()
    assert process.wait(timeout=30) == 143
    assert review.notice() == ""
    review.due_at(past())
    assert review.run("retry") == 0
    assert review.calls == 2


def test_vanished_runs_also_count_as_attempts(review):
    review.plan(CUT, CUT, {"block": True}, DONE)
    assert review.run() == 143
    review.due_at(past())
    assert review.run("retry") == 143
    review.due_at(past())
    process = subprocess.Popen(review.command("retry"), env=review.env, start_new_session=True)
    review.wait(lambda: review.calls == 3)
    os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    assert review.run("retry") == 0
    assert review.calls == 3
    assert today() in review.notice()


def test_second_run_does_not_start_while_one_is_running(review):
    review.plan({"block": True, **DONE}, DONE)
    process = review.start()
    assert review.run() == BUSY
    assert review.run("retry") == BUSY
    assert review.calls == 1
    review.release()
    assert process.wait(timeout=30) == 0
    assert not review.state.exists()


def test_second_run_does_not_start_while_the_model_outlives_the_launcher(review):
    review.plan({"block": True, **DONE}, DONE)
    process = review.start()
    os.kill(process.pid, signal.SIGKILL)
    process.wait()
    assert review.run("retry") == BUSY
    assert review.run() == BUSY
    assert review.calls == 1
    review.release()
    review.wait(lambda: review.run("retry") == 0)
    assert review.calls == 2
    assert not review.state.exists()


def test_process_left_behind_by_the_model_does_not_block_later_reviews(review):
    review.plan({"daemon": True, **DONE}, DONE)
    assert review.run() == 0
    daemon = int((review.root / "daemon").read_text())
    try:
        os.kill(daemon, 0)
        assert review.run() == 0
        assert review.calls == 2
    finally:
        os.kill(daemon, signal.SIGKILL)


@pytest.mark.parametrize(("hours", "shown"), [(1, False), (24, False), (26, True)])
def test_missed_retry_is_reported_after_a_day(review, hours, shown):
    review.plan(CUT)
    assert review.run() == 143
    review.due_at(datetime.now(SEOUL) - timedelta(hours=hours))
    assert ("cron" in review.notice()) == shown


def test_silent_hook_leaves_a_heartbeat(review):
    # The hook almost never prints, so silence alone cannot show that it still runs.
    assert review.notice() == ""
    beat = review.home / ".claude" / "hook-heartbeat" / "skill-review-status.py"
    assert beat.read_text().startswith(today())
    shutil.rmtree(beat.parent)
    beat.parent.write_text("not a directory")
    assert review.notice() == ""


def test_state_and_notice_hold_no_paths_or_model_output(review):
    review.plan({"exit": 1, "text": "PRIVATE model text"})
    assert review.run() == 1
    for text in (review.state.read_text(), review.notice()):
        assert str(review.root) not in text
        assert "PRIVATE" not in text
    assert review.state.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("content", ["", "{", "[]", '{"started": "x", "attempt": 1, "next": "soon"}'])
def test_unreadable_state_neither_breaks_a_session_nor_the_next_review(review, content):
    review.state.parent.mkdir(parents=True)
    review.state.write_text(content)
    assert review.notice() == ""
    review.plan(DONE)
    assert review.run() == 0
    assert review.calls == 1
    assert not review.state.exists()


def load_status():
    spec = importlib.util.spec_from_file_location("skill_review_status", SCRIPTS / "skill-review-status.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The first four shapes were taken from limit notices in real transcripts on 2026-12-28.
@pytest.mark.parametrize(("now", "text", "expected"), [
    ("2026-12-07 09:30", "resets Dec 11, 2pm (Asia/Seoul). Switch", "2026-12-11 14:00"),
    ("2026-12-07 09:30", "resets Dec 11, 2pm", "2026-12-11 14:00"),
    ("2026-12-07 09:30", "resets 2pm (Asia/Seoul)", "2026-12-07 14:00"),
    ("2026-12-07 09:30", "resets 5am (UTC)", "2026-12-07 14:00"),
    ("2026-12-07 15:30", "resets 2pm (Asia/Seoul)", "2026-12-08 14:00"),
    ("2026-12-07 09:30", "resets 12:30am (Asia/Seoul)", "2026-12-08 00:30"),
    ("2026-12-07 09:30", "resets 12pm (Asia/Seoul)", "2026-12-07 12:00"),
    ("2026-12-28 09:30", "resets Jan 1, 2pm (Asia/Seoul)", "2027-01-01 14:00"),
    ("2026-12-28 09:30", "resets Jan 1, 2027, 2pm (Asia/Seoul)", "2027-01-01 14:00"),
    ("2026-12-07 09:30", "resets Dec 1, 2pm (Asia/Seoul)", None),
    ("2026-12-07 09:30", "resets Dec 11, 2pm (Nowhere/Town)", None),
    ("2026-12-07 09:30", "resets Dec 41, 2pm (Asia/Seoul)", None),
    ("2026-12-07 09:30", "resets 14pm (Asia/Seoul)", None),
    ("2026-12-07 09:30", "resets soon", None),
])
def test_reset_time_is_read_from_the_notice(monkeypatch, now, text, expected):
    monkeypatch.setenv("TZ", "Asia/Seoul")
    time.tzset()
    try:
        read = load_status().reset_time(
            f"You've hit your Fable limit · {text}", datetime.fromisoformat(now).replace(tzinfo=SEOUL))
    finally:
        monkeypatch.undo()
        time.tzset()
    wanted = datetime.fromisoformat(expected).replace(tzinfo=SEOUL).timestamp() if expected else None
    assert read == wanted
