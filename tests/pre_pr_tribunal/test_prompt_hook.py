"""Natural-language and explicit Tribunal request routing reminders."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

from pre_pr_tribunal.prompt_hook import classify_request


HOOK = Path(__file__).resolve().parents[2] / "hooks/pre_pr_tribunal/prompt_hook.py"
CONTINUATION_HOOK = Path(__file__).resolve().parents[2] / "hooks/general-continuation-hook.py"


def run_hook(runtime: str, payload: object) -> str:
    result = subprocess.run(
        [sys.executable, str(HOOK), runtime],
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout


@pytest.mark.parametrize("runtime", ["claude", "codex"])
def test_natural_and_explicit_requests_get_distinct_one_round_guidance(runtime):
    natural = run_hook(runtime, {"prompt": "심사하되 50으로 하자"})
    explicit = run_hook(runtime, {"prompt": "$pre-pr-tribunal 진행"})
    assert natural != explicit
    if runtime == "codex":
        natural_output = json.loads(natural)["hookSpecificOutput"]
        explicit_output = json.loads(explicit)["hookSpecificOutput"]
        assert natural_output["hookEventName"] == "UserPromptSubmit"
        assert explicit_output["hookEventName"] == "UserPromptSubmit"
        natural = natural_output["additionalContext"]
        explicit = explicit_output["additionalContext"]
    assert "자연어 심사 요청" in natural
    assert "명시적 pre-pr-tribunal 호출" in explicit
    for message in (natural, explicit):
        assert "policy-preview" in message
        assert "최대 1라운드" in message
        assert "FAIL/INCONCLUSIVE" in message
        assert "새 명시적 사용자 요청" in message
        assert "100 자동" in message
        assert "auto-run-grant" in message
        assert "최초 심사 포함 최대 3라운드" in message
        assert "숫자 100" in message
        assert "고르라고 묻지 않고" in message
        assert "강도 선택에서" not in message


@pytest.mark.parametrize(
    "prompt",
    ["심사를 해줘", "심사 좀 해줘", "트리뷰날을 진행해줘", "트리뷰날 한 번 돌려줘"],
)
def test_common_affirmative_phrases_are_natural_requests(prompt):
    assert classify_request(prompt) == "natural"


@pytest.mark.parametrize(
    ("prompt", "kind"),
    [
        ("심사해줘. 실패하면 자동 수정하지 마", "natural"),
        ("$pre-pr-tribunal 진행하되 자동 재심사하지 마", "explicit"),
        ("please run $pre-pr-tribunal", "explicit"),
        ("$pre-pr-tribunal", "explicit"),
        ("$pre-pr-tribunal 진행", "explicit"),
        ("$pre-pr-tribunal 돌려", "explicit"),
        ("$pre-pr-tribunal review this PR", "explicit"),
        ("$pre-pr-tribunal review this PR?", "explicit"),
        ("$pre-pr-tribunal do not auto-fix", "explicit"),
        ("/pre-pr-tribunal don't commit changes", "explicit"),
        ("$pre-pr-tribunal without automatic retries", "explicit"),
        ("/pre-pr-tribunal skip automatic retries", "explicit"),
        ("/pre-pr-tribunal no auto-fix", "explicit"),
        ("/pre-pr-tribunal do not run tests", "explicit"),
        ("/pre-pr-tribunal do not run it twice", "explicit"),
        ("/pre-pr-tribunal without running it twice", "explicit"),
        ("/pre-pr-tribunal instead of normal review", "explicit"),
        ("/pre-pr-tribunal no need to run tests", "explicit"),
        ("/pre-pr-tribunal not needed for auto-fix", "explicit"),
        ("$pre-pr-tribunal: do not auto-fix", "explicit"),
        ("/pre-pr-tribunal, do not run tests", "explicit"),
        ("Please run /pre-pr-tribunal do not auto-fix", "explicit"),
        ("Could you use $pre-pr-tribunal don't commit changes", "explicit"),
        ("run /pre-pr-tribunal without automatic retries", "explicit"),
        ("Please run /pre-pr-tribunal do not run it twice", "explicit"),
        ("/pre-pr-tribunal on commit abc", "explicit"),
        ("/pre-pr-tribunal on commit abc?", "explicit"),
        ("/pre-pr-tribunal HEAD 기준으로", "explicit"),
        ("/pre-pr-tribunal intensity=50", "explicit"),
        ("$pre-pr-tribunal 시작합니다", "explicit"),
        ("Please run the $pre-pr-tribunal", "explicit"),
        ("Can you run $pre-pr-tribunal?", "explicit"),
        ("Could you run $pre-pr-tribunal?", "explicit"),
        ("Would you invoke /pre-pr-tribunal?", "explicit"),
        ("Can you please run $pre-pr-tribunal?", "explicit"),
        ("run /pre-pr-tribunal instead of the normal review", "explicit"),
        ("use /pre-pr-tribunal without asking", "explicit"),
        ("please run /pre-pr-tribunal not the codex reviewer", "explicit"),
        ("이번에는 $pre-pr-tribunal 진행해줘", "explicit"),
        ("심사해줘. " + "검토 범위 설명 " * 50, "natural"),
    ],
)
def test_affirmative_review_request_survives_unrelated_limits(prompt, kind):
    assert classify_request(prompt) == kind
    assert run_hook("codex", {"prompt": prompt})


@pytest.mark.parametrize(
    "prompt",
    [
        "트리뷰날에 A와 B 모델이 다른 이유는?",
        "코드 리뷰해줘",
        "#noreminder 심사해줘",
        "$pre-pr-tribunal-extra",
        "심사하지 마",
        "심사를 하지 마",
        "트리뷰날 하지 말아줘",
        "심사하면 얼마나 걸려?",
        "심사해야 할까?",
        "$pre-pr-tribunal 하지 마",
        "심사해줘. 아니, 하지 마",
        "트리뷰날을 취소해줘",
        "please don't run $pre-pr-tribunal",
        "Please do not run the $pre-pr-tribunal",
        "Please don't ever run $pre-pr-tribunal",
        "I'd rather not run $pre-pr-tribunal",
        "/pre-pr-tribunal 실행은 하지 마",
        "/pre-pr-tribunal 이번엔 하지 마",
        "/pre-pr-tribunal 지금은 취소",
        "/pre-pr-tribunal 아직 실행하지 마",
        "/pre-pr-tribunal 은 하지 마",
        "/pre-pr-tribunal 절대 하지 마",
        "심사해줘. 아니, 오늘은 하지 마",
        "Please explain how to run $pre-pr-tribunal",
        "Can you explain how to use $pre-pr-tribunal?",
        "/pre-pr-tribunal 실행 방법은?",
        "/pre-pr-tribunal 실행 방법 알려줘",
        "$pre-pr-tribunal what does it do",
        "/pre-pr-tribunal 말고 일반 코드 리뷰 해줘",
        "/pre-pr-tribunal 대신 일반 리뷰",
        "/pre-pr-tribunal 없이 리뷰만",
        "/pre-pr-tribunal 필요 없어",
        "/pre-pr-tribunal 안 돌려도 돼",
        "/pre-pr-tribunal not now",
        "$pre-pr-tribunal skip this time",
        "/pre-pr-tribunal 돌리지 마",
        "/pre-pr-tribunal 쓰지 마",
        "/pre-pr-tribunal don't run it",
        "/pre-pr-tribunal do not run",
        "/pre-pr-tribunal do not run it now",
        "/pre-pr-tribunal don't use the tribunal today",
        "/pre-pr-tribunal without running it",
        "/pre-pr-tribunal without running it now",
        "/pre-pr-tribunal skip it for now",
        "/pre-pr-tribunal later today",
        "/pre-pr-tribunal no thanks",
        "/pre-pr-tribunal instead, use normal review",
        "/pre-pr-tribunal do not run it. Just explain the policy.",
        "/pre-pr-tribunal skip this time, do a normal review",
        "/pre-pr-tribunal without running it, explain the policy",
        "/pre-pr-tribunal not needed",
        "/pre-pr-tribunal no need to run",
        "/pre-pr-tribunal no, skip it",
        "/pre-pr-tribunal skip the tribunal please",
        "$pre-pr-tribunal: do not run it",
        "/pre-pr-tribunal, skip it for now",
        "/pre-pr-tribunal, what does it do?",
        "/pre-pr-tribunal; explain the policy",
        "/pre-pr-tribunal no tribunal",
        "/pre-pr-tribunal no",
        "Please run /pre-pr-tribunal later today",
        "Could you use $pre-pr-tribunal not now",
        "run /pre-pr-tribunal no thanks",
        "Please run /pre-pr-tribunal do not run it",
        "run /pre-pr-tribunal instead, use normal review",
        "/pre-pr-tribunal 은 뭐야",
        "/pre-pr-tribunal 이 뭐야",
        "/pre-pr-tribunal 에 대해 설명해줘",
        "/pre-pr-tribunal 동작 원리 설명해줘",
        "/pre-pr-tribunal 결과 왜 FAIL이야",
        "/pre-pr-tribunal: what does it do",
        "/pre-pr-tribunal?",
        "명시적 $pre-pr-tribunal 실행 방법은?",
        "그 $pre-pr-tribunal 진행 상황 알려줘",
        "문서에서 $pre-pr-tribunal 실행 방법을 설명해줘",
        "이번에는 $pre-pr-tribunal 실행 방법만 알려줘",
        "명시적 $pre-pr-tribunal과 자연어 심사의 차이는?",
    ],
)
def test_discussion_or_unrelated_review_does_not_route_to_tribunal(prompt):
    assert classify_request(prompt) is None
    assert run_hook("codex", {"prompt": prompt}) == ""


@pytest.mark.parametrize("payload", [[1, 2], {"prompt": 12}, {"prompt": "심사해줘", "is_subagent": True}])
def test_invalid_or_child_prompt_is_silent(payload):
    assert run_hook("codex", payload) == ""


def test_prior_keep_going_request_does_not_override_fail_stop():
    result = subprocess.run(
        [sys.executable, str(CONTINUATION_HOOK)],
        input=json.dumps({"prompt": "심사 끝까지 계속해"}, ensure_ascii=False),
        text=True,
        capture_output=True,
        check=True,
    )
    assert "[CONTINUOUS-EXEC]" in result.stdout
    assert "한 요청당 한 결정 라운드" in result.stdout
    assert "자동 수정·커밋·재심사는 하지 않는다" in result.stdout
    assert "100 자동" in result.stdout
    assert "auto-run-grant" in result.stdout


@pytest.mark.parametrize("runtime", ["claude", "codex"])
@pytest.mark.parametrize("answer", ["100", "100 자동", "진행"])
def test_selection_answer_alone_does_not_grant_or_route_a_review(runtime, answer, tmp_path):
    result = subprocess.run(
        [sys.executable, str(HOOK), runtime],
        input=json.dumps({"prompt": answer}, ensure_ascii=False),
        text=True, capture_output=True, check=True, cwd=tmp_path,
    )
    assert result.stdout == ""
    assert not (tmp_path / ".review").exists()
