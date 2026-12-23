"""precompact-handoff.sh 가 언제 압축을 막는지 고정한다 (issue #353)."""
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

HOOK = Path(__file__).parents[1] / "hooks" / "precompact-handoff.sh"


def run_hook(tmp_path: Path, trigger: str, gate: str | None = None, age: int | None = None) -> str:
    project = tmp_path / "project"
    project.mkdir()
    if age is not None:
        handoff = project / "HANDOFF.session.md"
        handoff.write_text("state\n", encoding="utf-8")
        os.utime(handoff, (time.time() - age,) * 2)
    env = {k: v for k, v in os.environ.items() if not k.startswith("HANDOFF_")}
    env.update(CLAUDE_HOOK_HEARTBEAT_DIR=str(tmp_path / "beats"), CLAUDE_PROJECT_DIR=str(project))
    if gate is not None:
        env["HANDOFF_GATE"] = gate
    result = subprocess.run(
        ["bash", str(HOOK)], input=json.dumps({"trigger": trigger}),
        env=env, text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


# Claude Code는 막힌 자동 압축을 건너뛰고 대화를 압축 없이 이어가므로 기본값은 막지 않는다.
@pytest.mark.parametrize("gate", [None, "", "warn"])
@pytest.mark.parametrize("age", [None, 700], ids=["missing", "stale"])
def test_auto_compaction_passes_unless_the_gate_is_chosen(
    tmp_path: Path, gate: str | None, age: int | None
) -> None:
    output = run_hook(tmp_path, "auto", gate, age)

    assert '"decision"' not in output
    # 종료 코드 0의 stdout 은 압축 요약의 지침이 되므로 요약기가 할 수 있는 일을 적는다.
    assert "In the summary, keep" in output
    assert "/handoff" not in output


@pytest.mark.parametrize("trigger, gate", [("auto", "auto"), ("auto", "block"), ("manual", "block")])
def test_a_chosen_gate_still_blocks(tmp_path: Path, trigger: str, gate: str) -> None:
    reply = json.loads(run_hook(tmp_path, trigger, gate))

    assert reply["decision"] == "block"
    # 막힌 압축은 이어지지 않으므로 다시 시도하는 방법을 알린다.
    assert "will proceed" not in reply["reason"]
    assert "/compact" in reply["reason"]


@pytest.mark.parametrize("gate", [None, "auto"])
def test_manual_compaction_is_not_blocked(tmp_path: Path, gate: str | None) -> None:
    assert '"decision"' not in run_hook(tmp_path, "manual", gate)


@pytest.mark.parametrize("gate", [None, "auto", "block"])
def test_a_fresh_handoff_gives_no_output(tmp_path: Path, gate: str | None) -> None:
    assert run_hook(tmp_path, "auto", gate, age=5) == ""
