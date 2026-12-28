#!/usr/bin/env python3
"""정기 스킬 검토가 끝났는지 기록하고, 다시 시도할 때와 사용자에게 알릴 때를 정한다.

weekly-skill-review.sh 가 잠금을 쥔 채 begin 과 end 를 부르고, SessionStart 훅이 notice 를 부른다.

  begin run|retry            실행을 시작한다고 적는다. retry 는 다시 시도할 때가 아니면 1로 끝난다.
  end <종료 코드> <로그> <이번 출력의 시작 위치> [no-report]
                             결과를 적는다. 성공이면 상태 파일을 지운다.
  notice                     사용자가 알아야 할 것이 있으면 systemMessage 한 줄을 낸다.

begin 이 "미완료"를 먼저 적으므로, 결과를 적지 못하고 사라진 실행도 끊긴 실행으로 남는다.
상태 파일에는 시각, 횟수, 정해진 사유 문구만 넣는다. 경로나 모델 출력은 넣지 않는다.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

STATE = Path.home() / ".claude" / "logs" / "weekly-skill-review.state.json"
ATTEMPTS = 3
# Claude를 끝낸 쪽(배포 등)이 아직 일하고 있을 수 있어 끊긴 직후에는 다시 돌리지 않는다.
CUT_DELAY = timedelta(minutes=10)
# 재시도 cron은 하루 한 번 돈다. 예정 시각에서 이만큼 지났으면 돌지 않은 것이다.
OVERDUE = timedelta(hours=25)
FAR = timedelta(days=31)
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
LIMIT = re.compile(r"hit your [^\n]{0,60}?limit[^\n]*")
RESET = re.compile(
    r"resets (?:(?P<month>[A-Z][a-z]{2}) (?P<day>\d{1,2}), (?:(?P<year>\d{4}), )?)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?(?P<half>[ap]m)\b(?: \((?P<zone>[^)\n]+)\))?")


def load() -> dict:
    """상태를 읽는다. 없거나 모양이 다르면 빈 기록으로 본다."""
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
        moment = state["next"]
        failed = state.get("failed")
        if (isinstance(state["started"], str) and isinstance(state["attempt"], int)
                and (moment is None or isinstance(moment, (int, float)))
                and (failed is None or isinstance(failed, str))):
            return state
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return {}


def save(state: dict) -> None:
    temporary = STATE.with_name(f"{STATE.name}.{os.getpid()}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(state, stream, ensure_ascii=False)
    os.replace(temporary, STATE)


def give_up(state: dict, reason: str) -> None:
    state.update(next=None, failed=f"{state['started']}, {reason}")
    save(state)
    print(f"skill-review-status: 실패로 끝남 ({reason})")


def reset_time(text: str, now: datetime) -> float | None:
    """한도 안내문에서 풀리는 시각을 읽는다. 날짜가 없으면 다음에 오는 그 시각이다."""
    match = RESET.search(text)
    if not match:
        return None
    try:
        zone = ZoneInfo(match["zone"]) if match["zone"] else None
        here = now.astimezone(zone)
        hour = int(match["hour"])
        if not 1 <= hour <= 12:
            return None
        moment = here.replace(hour=hour % 12 + (12 if match["half"] == "pm" else 0),
                              minute=int(match["minute"] or 0), second=0, microsecond=0)
        if match["month"]:
            moment = moment.replace(year=int(match["year"] or here.year),
                                    month=MONTHS.index(match["month"]) + 1, day=int(match["day"]))
            if moment <= here and not match["year"]:
                moment = moment.replace(year=here.year + 1)
        elif moment <= here:
            moment += timedelta(days=1)
    except (ValueError, KeyError, OSError):  # 없는 달·날짜·시간대
        return None
    return moment.timestamp() if here < moment <= here + FAR else None


def begin(mode: str) -> int:
    state, now = load(), datetime.now().astimezone()
    attempt = 1
    if mode == "retry":
        if state.get("next") is None:
            return 1
        attempt = state["attempt"] + 1
        if attempt > ATTEMPTS:
            give_up(state, "끝났다는 기록 없이 사라짐")
            return 1
        if now.timestamp() < state["next"]:
            return 1
    save({"started": f"{now:%Y-%m-%d %H:%M}", "attempt": attempt, "next": now.timestamp(),
          "failed": state.get("failed")})
    print(f"skill-review-status: 시도 {attempt}/{ATTEMPTS}")
    return 0


def end(code: int, log: str, start: str, missing: str) -> int:
    if code == 0:
        STATE.unlink(missing_ok=True)
        return 0
    state, now = load(), datetime.now().astimezone()
    if not state:
        state = {"started": f"{now:%Y-%m-%d %H:%M}", "attempt": ATTEMPTS, "next": None, "failed": None}
    output = ""
    if start:
        with open(log, "rb") as stream:
            stream.seek(int(start))
            output = stream.read().decode("utf-8", "replace")
    limit = LIMIT.search(output)
    again = None
    if missing:
        reason = "보고서를 남기지 않음"
    elif code > 128:
        reason = f"실행이 중간에 끊김, 종료 코드 {code}"
        again = (now + CUT_DELAY).timestamp()
    elif limit:
        again = reset_time(limit[0], now)
        reason = "사용량 한도에 닿음"
    elif not start:
        reason = f"모델을 부르기 전에 멈춤, 종료 코드 {code}"
    else:
        reason = f"종료 코드 {code}"
    if again is None or state["attempt"] >= ATTEMPTS:
        give_up(state, reason)
        return 0
    state["next"] = again
    save(state)
    print(f"skill-review-status: {reason}, {datetime.fromtimestamp(again):%Y-%m-%d %H:%M} 뒤에 다시 시도")
    return 0


def notice() -> int:
    # 평소에는 출력이 없어 훅이 돌지 않아도 티가 나지 않는다. 그래서 하트비트를 남긴다(hooks/README.md).
    beats = Path(os.environ.get("CLAUDE_HOOK_HEARTBEAT_DIR") or Path.home() / ".claude" / "hook-heartbeat")
    try:
        beats.mkdir(parents=True, exist_ok=True)
        (beats / Path(__file__).name).write_text(f"{datetime.now().astimezone().isoformat()}\n")
    except OSError:
        pass
    state, lines = load(), []
    if state.get("failed"):
        lines.append(f"⚠️ 정기 스킬 검토가 실패했습니다({state['failed']}). 다음에 성공하면 이 알림은 사라집니다.")
    if state.get("next") is not None and datetime.now().timestamp() > state["next"] + OVERDUE.total_seconds():
        lines.append(f"⚠️ 정기 스킬 검토({state['started']} 시작)가 끝나지 않았고 예정된 재시도도 돌지 않았습니다. "
                     "재시도용 cron 줄이 있는지 확인하세요.")
    if lines:
        lines.append("   기록: ~/.claude/logs/weekly-skill-review.log")
        print(json.dumps({"systemMessage": "\n".join(lines)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    command, *arguments = sys.argv[1:]
    if command == "begin":
        sys.exit(begin(arguments[0]))
    if command == "end":
        sys.exit(end(int(arguments[0]), arguments[1], arguments[2], arguments[3]))
    if command == "notice":
        sys.exit(notice())
    sys.exit(f"unknown command: {command}")
