#!/bin/bash
# 다른 호스트에서 실행: 개인 Claude Code 자산 설치 (스킬 + 커맨드 + 셸 함수 + 스크립트 + 지침)
# Installer-owned command lookup: never inherit the caller's PATH while
# selecting tools that install the credential-bearing launcher.
PATH=/usr/bin:/bin
export PATH
set -e
SCRIPT_SOURCE=${BASH_SOURCE[0]}
case "$SCRIPT_SOURCE" in
  */*) SCRIPT_DIR=${SCRIPT_SOURCE%/*} ;;
  *) SCRIPT_DIR=. ;;
esac
REPO_DIR="$(cd -- "$SCRIPT_DIR" && pwd -P)"
# shellcheck source=scripts/lib/link-safely.sh
. "$REPO_DIR/scripts/lib/link-safely.sh"
# shellcheck source=scripts/lib/private-file.sh
. "$REPO_DIR/scripts/lib/private-file.sh"

if [ "$#" -eq 0 ]; then
  INSTALL_MODE=full
elif [ "$#" -eq 1 ] && [ "$1" = "--launcher-only" ]; then
  INSTALL_MODE=launcher-only
else
  echo "Usage: $0 [--launcher-only]" >&2
  exit 2
fi

if ! assert_trusted_command_path "$PATH"; then
  echo "[install] 오류: installer command path가 안전하지 않다" >&2
  exit 1
fi

# launcher가 credential을 읽기 전 다른 local principal이 entrypoint/target을
# 치환할 수 없도록, 설치 작업에 앞서 기존 전체 경로 체인을 fail-closed 검사한다.
preflight_host_launcher_path() {
  local launcher_path
  for launcher_path in \
    "$HOME" \
    "$HOME/.local" \
    "$HOME/.local/bin" \
    "$HOME/.local/lib" \
    "$HOME/.local/lib/jhw-control-host"
  do
    if { [ -e "$launcher_path" ] || [ -L "$launcher_path" ]; } && \
       ! assert_private_path_chain "$launcher_path"; then
      echo "[install] 오류: launcher 설치 경로가 안전하지 않다" >&2
      return 1
    fi
  done
}

install_host_launcher() {
  local host_launcher_dir host_launcher host_launcher_tmp
  private_dir "$HOME/.local"
  private_dir "$HOME/.local/bin"
  private_dir "$HOME/.local/lib"
  host_launcher_dir="$HOME/.local/lib/jhw-control-host"
  host_launcher="$host_launcher_dir/jhw-control-host.py"
  private_dir "$host_launcher_dir"
  if ! assert_private_path_chain \
    "$HOME" "$HOME/.local" "$HOME/.local/bin" "$HOME/.local/lib" "$host_launcher_dir"; then
    echo "[install] 오류: launcher 설치 경로가 안전하지 않다" >&2
    return 1
  fi
  if [ -d "$host_launcher" ]; then
    echo "[install] 오류: launcher 설치 대상이 디렉터리다" >&2
    return 1
  fi
  host_launcher_tmp="$(mktemp "$host_launcher_dir/.jhw-control-host.XXXXXX")"
  if ! install -m 0500 "$REPO_DIR/scripts/jhw-control-host.py" "$host_launcher_tmp"; then
    rm -f -- "$host_launcher_tmp"
    return 1
  fi
  if ! mv -fT -- "$host_launcher_tmp" "$host_launcher"; then
    rm -f -- "$host_launcher_tmp"
    return 1
  fi
  link_safely "$host_launcher" "$HOME/.local/bin/jhw-control-host"
  echo "[install] host-control launcher 설치: ~/.local/bin/jhw-control-host"
}

preflight_host_launcher_path
if [ "$INSTALL_MODE" = launcher-only ]; then
  install_host_launcher
  exit 0
fi

private_dir "$HOME/.claude"

# 1) 스킬 심볼릭 링크 (skills/ 아래 모든 스킬 자동 링크, repo pull 시 자동 갱신)
private_dir ~/.claude/skills
SKILL_ARCHIVE=~/.claude/archive/skills-replaced/"$(date +%Y%m%d%H%M%S)-$$"
for d in "$REPO_DIR"/skills/*/; do
  name="$(basename "$d")"
  case "$name" in
    pre-pr-tribunal|backlog-drain) continue ;;
  esac
  # 백업을 ~/.claude/skills/ 밖(아카이브)으로 빼는 게 핵심이다. 옆에 두면 사본에
  # SKILL.md 가 남아 중복 스킬로 로드된다 — scripts/lib/link-safely.sh 주석 참조.
  if link_safely "${d%/}" ~/.claude/skills/"$name" "$SKILL_ARCHIVE"; then
    echo "[install] 스킬 링크: ~/.claude/skills/$name"
  fi
done

# 2) plug 함수 source (중복 방지)
if grep -q "claude-config/shell/plug.sh" ~/.bashrc 2>/dev/null; then
  echo "[install] plug 함수 이미 등록됨"
else
  echo "source $REPO_DIR/shell/plug.sh" >> ~/.bashrc
  echo "[install] plug 함수 추가 -> ~/.bashrc"
fi

# 3) 개인 스크립트 심볼릭 링크
private_dir ~/.claude/scripts
SCRIPT_LINKS=0
for f in stop-text-required.py timestamp-hook.py bg-hud-complete.py hook-selfcheck.py delegation-ratio.py codex-delegation-ratio.py context-bar.sh apex-toggle.sh weekly-skill-review.sh weekly-skill-review-settings.json skill-review-status.py artifact-outbox.py windows-file-link.py win-ps; do
  [ -f "$REPO_DIR/scripts/$f" ] || continue
  link_safely "$REPO_DIR/scripts/$f" ~/.claude/scripts/"$f" && SCRIPT_LINKS=$((SCRIPT_LINKS + 1))
done
echo "[install] 스크립트 링크: ~/.claude/scripts/ (${SCRIPT_LINKS}개)"

# 3.25) Project Control host launcher — 설치 시 credential 조회/실행은 하지 않는다.
install_host_launcher

# 3.5) 커스텀 훅 심볼릭 링크 (hooks/ 전체 — repo pull 시 자동 갱신)
private_dir ~/.claude/hooks
HOOK_LINKS=0
for f in "$REPO_DIR"/hooks/*.py "$REPO_DIR"/hooks/*.sh; do
  [ -f "$f" ] || continue
  case "$(basename "$f")" in
    task_nudge.py|task-nudge-claude.py|task-nudge-codex.py|task-nudge.sh) continue ;;
  esac
  link_safely "$f" ~/.claude/hooks/"$(basename "$f")" && HOOK_LINKS=$((HOOK_LINKS + 1))
done
# set -e 아래에서 link_safely 가 && 목록의 마지막 명령이면 실패 시 스크립트가
# 중단된다. 여기서는 경고 후 계속 진행하는 게 의도다.
if [ -f "$REPO_DIR/hooks/README.md" ]; then
  link_safely "$REPO_DIR/hooks/README.md" ~/.claude/hooks/README.md || true
fi
echo "[install] 훅 링크: ~/.claude/hooks/ (${HOOK_LINKS}개)"

# 3.75) session-handoff 커맨드 링크 — 다른 로컬 커맨드는 건드리지 않는다.
private_dir ~/.claude/commands
COMMAND_LINKS=0
for f in handoff.md resume.md; do
  if link_safely "$REPO_DIR/commands/$f" ~/.claude/commands/"$f"; then
    COMMAND_LINKS=$((COMMAND_LINKS + 1))
  else
    echo "[install] 오류: session-handoff 커맨드 $f 링크 실패" >&2
    exit 1
  fi
done
echo "[install] session-handoff 커맨드 링크: ~/.claude/commands/ (${COMMAND_LINKS}개)"

# Codex는 기존 이어받기 명령의 본문을 이 스킬에서 읽는다.
CODEX_SKILLS_DIR="$HOME/.codex/skills"
HANDOFF_RESUME_SOURCE="$REPO_DIR/codex-skills/handoff-resume"
HANDOFF_RESUME_LINK="$CODEX_SKILLS_DIR/handoff-resume"
mkdir -p -m 0700 "$HOME/.codex" "$CODEX_SKILLS_DIR"
if ! ln -sT -- "$HANDOFF_RESUME_SOURCE" "$HANDOFF_RESUME_LINK" 2>/dev/null &&
   [ "$(readlink -- "$HANDOFF_RESUME_LINK" 2>/dev/null)" != "$HANDOFF_RESUME_SOURCE" ]; then
  echo "[install] 오류: Codex handoff-resume 링크 설치 실패 ($HANDOFF_RESUME_LINK)" >&2
  exit 1
fi
echo '[install] Codex 스킬 링크: ~/.codex/skills/handoff-resume'

# 4) 전역 지침 머지 (env-aware) — 항상 global-guidance, 환경에 있는 것만 추가 import.
#    OMC 블록(inline/file-split 무관)은 절대 건드리지 않고 claude-config:START/END 블록만 관리.
CLAUDE_MD="$HOME/.claude/CLAUDE.md"
# global-guidance.md는 아래 task-nudge 설치에서 Codex 지침과 함께 갱신한다.
# 위반 사례 아카이브: append-only 로그라 cp 로 덮으면 로컬 추가분이 유실된다.
# 심볼릭 링크로 저장소 파일을 직접 가리켜 드리프트 자체를 없앤다.
private_dir ~/.claude/archive
ln -sfn "$REPO_DIR/claude-md/archive/violations.md" ~/.claude/archive/violations.md
# 상황별 지침: 전역 지침이 "언제 읽을지"만 남기고 본문은 여기서 필요할 때 읽는다. 링크라 pull 시 자동 갱신된다.
if [ -e ~/.claude/guidance ] && [ ! -L ~/.claude/guidance ]; then
  echo "[install] 경고: ~/.claude/guidance 가 링크가 아니라 상황별 지침 링크를 건너뜀" >&2
else
  ln -sfn "$REPO_DIR/claude-md/guidance" ~/.claude/guidance
fi
IMPORTS="@global-guidance.md"
if grep -qi "notion" "$HOME/.claude.json" 2>/dev/null; then
  install_doc "$REPO_DIR/claude-md/CLAUDE-notion.md" ~/.claude/CLAUDE-notion.md
  IMPORTS="$IMPORTS
@CLAUDE-notion.md"; NOTION="있음"
else
  rm -f ~/.claude/CLAUDE-notion.md 2>/dev/null; NOTION="없음(skip)"
fi
RTK_AVAILABLE=0
for RTK_CANDIDATE in "$HOME/.local/bin/rtk" /usr/local/bin/rtk /usr/bin/rtk; do
  if [ -x "$RTK_CANDIDATE" ] && [ ! -d "$RTK_CANDIDATE" ]; then
    RTK_AVAILABLE=1
    break
  fi
done
if [ "$RTK_AVAILABLE" -eq 1 ]; then
  install_doc "$REPO_DIR/claude-md/RTK.md" ~/.claude/RTK.md
  IMPORTS="$IMPORTS
@RTK.md"; RTK="있음"
else
  rm -f ~/.claude/RTK.md 2>/dev/null; RTK="없음(skip)"
fi
python3 - "$CLAUDE_MD" "$IMPORTS" "$REPO_DIR/scripts/lib" <<'PY'
import sys, os, re
f, imports, libdir = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, libdir)
from private_config import write_private
START = "<!-- claude-config:START (managed by install.sh — do not edit between markers) -->"
END = "<!-- claude-config:END -->"
block = START + "\n" + imports + "\n" + END + "\n"
text = open(f).read() if os.path.exists(f) else ""
LEGACY_H = "# 전역 지침 (모든 Claude Code 세션 공통)"
if START in text and END in text:
    text = re.sub(re.escape(START) + r".*?" + re.escape(END) + r"\n?", block, text, flags=re.S)
    print("[install] CLAUDE.md 전역지침 블록 갱신")
else:
    # 레거시: 전역지침이 CLAUDE.md 에 인라인으로 박혀 있던 호스트.
    # 그대로 두고 블록만 덧붙이면 지침이 2벌이 되므로, 인라인 구간을 블록으로 치환한다.
    # 구간 끝 = 이후 첫 외부 블록 주석(<!-- ... -->) 또는 EOF. OMC 블록은 앞쪽이라 무관.
    i = text.find(LEGACY_H)
    # 구간 끝을 잘못 잡으면 CLAUDE.md 의 엉뚱한 부분이 지워지므로, 삭제 전에 구간을 검증한다.
    # 구간 중간에 일반 HTML 주석이 있으면 조기 종료되어 뒷부분이 잔류하는데,
    # 그 경우 잔류분에 지침 헤딩이 남는 것으로 탐지된다. 확신이 없으면 삭제하지 않는다.
    GUIDE_ANCHORS = ("## 공통 작업 규칙", "## 진행상황 보고", "## BG 완료 알림")
    if i != -1:
        m = re.compile(r"^<!--", re.M).search(text, i + len(LEGACY_H))
        j = m.start() if m else len(text)
        region, tail = text[i:j], text[j:]
        safe = ("## 공통 작업 규칙" in region) and not any(a in tail for a in GUIDE_ANCHORS)
        if safe:
            n = text.count("\n", i, j)
            text = text[:i] + block + ("\n" if j < len(text) else "") + text[j:]
            print("[install] 레거시 인라인 전역지침 %d줄 제거 → @global-guidance.md import 로 대체" % n)
        else:
            if text and not text.endswith("\n"):
                text += "\n"
            text += "\n" + block
            print("[install] 경고: 레거시 인라인 구간을 안전하게 특정하지 못해 삭제하지 않았다.")
            print("[install]       CLAUDE.md 에 전역지침이 인라인/import 두 벌로 남는다 — 인라인 부분을 직접 지워라.")
    else:
        if text and not text.endswith("\n"):
            text += "\n"
        text += "\n" + block
        print("[install] CLAUDE.md 전역지침 블록 신규 추가")
if write_private(f, text) == "unchanged":
    print("[install] CLAUDE.md 변경 없음 — 백업 생성 안 함")
PY
echo "[install] 전역지침 머지 — notion: $NOTION, rtk: $RTK (OMC 블록 미변경)"

# 5) 훅 배선 — stop-text-required가 빈 보고·영어 본문을 함께 검사한다. 멱등·가산·백업.
#    statusLine(context-bar) 교체와 CLAUDE.md 머지는 별도 검토 대상이라 여기서 다루지 않음.
SETTINGS="$HOME/.claude/settings.json"
python3 - "$SETTINGS" "$NOTION" "$REPO_DIR/scripts/lib" <<'PY'
import json, sys
f = sys.argv[1]
notion = (len(sys.argv) > 2 and sys.argv[2] == "있음")
sys.path.insert(0, sys.argv[3])
from private_config import write_private

class DuplicateKeyError(ValueError):
    pass

def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise DuplicateKeyError
        value[key] = item
    return value

try:
    with open(f) as fh:
        d = json.load(fh, object_pairs_hook=unique_object)
except FileNotFoundError:
    d = {}
except DuplicateKeyError:
    print("[install] settings.json 오류: duplicate JSON key", file=sys.stderr)
    raise SystemExit(1)
hooks = d.setdefault("hooks", {})

import os
HOME = os.path.expanduser("~")

def norm(c):
    # 같은 훅이 절대경로/$HOME 두 표기로 들어와도 동일 배선으로 보게 한다.
    # (표기만 다른 중복 배선은 이벤트당 훅이 2회 발화한다)
    return (c or "").replace(HOME, "$HOME")

def ensure(event, command, matcher=None):
    groups = hooks.setdefault(event, [])
    for g in groups:
        for h in g.get("hooks", []):
            if norm(h.get("command")) == norm(command):
                # 커맨드가 같아도 matcher 가 낡았으면 갱신한다.
                # (안 하면 PI_MATCH 등 matcher 변경이 영영 배포되지 않는다)
                if matcher is not None and g.get("matcher") != matcher and len(g.get("hooks", [])) == 1:
                    g["matcher"] = matcher
                    changed.append("%s matcher 갱신" % event)
                return False  # 이미 있음 → 멱등 skip
    grp = {"hooks": [{"type": "command", "command": command}]}
    if matcher is not None:
        grp["matcher"] = matcher
    groups.append(grp)
    return True

S = "$HOME/.claude/scripts"
H = "$HOME/.claude/hooks"
ts = "python3 %s/timestamp-hook.py" % S
st = "python3 %s/stop-text-required.py" % S  # 두 검사를 같은 링크·Stop 명령으로 배포
gc = "python3 %s/general-continuation-hook.py" % H
bt = "python3 %s/bg-task-progress-hook.py" % H
pi = "python3 %s/post-info-tool-continuation-hook.py" % H
nc = "python3 %s/notion-continuous-exec-hook.py" % H
pa = "python3 %s/post-action-tool-report-hook.py" % H
dn = "python3 %s/delegate-nudge-hook.py" % H
an = "python3 %s/agent-name-delivery-hook.py" % H
vh = "python3 %s/verification-command-hygiene-hook.py" % H
nr = "python3 %s/notion-recall-trigger-hook.py" % H
hc = "python3 %s/handoff-checkpoint-hook.py" % H
cg = "python3 %s/control-char-guard-hook.py" % H
ph = "%s/precompact-handoff.sh" % H
rs = "python3 %s/skill-review-status.py notice" % S
CG_MATCH = "Edit|Write|MultiEdit|NotebookEdit"
PA_MATCH = ("mcp__jhw-notion__jhw_(record|note|delete|start|close|report_export)|"
            "mcp__notion__notion-(create-pages|update-page|create-database|update-data-source|"
            "create-comment|duplicate-page|move-pages)")
added = []
changed = []
removed = []
# 더 이상 배선하지 않는 훅(소음) — 기존 settings.json 에서 정확히 일치하는 명령만 제거한다.
# 스크립트 파일은 그대로 두고 배선만 끊는다. 무관한 훅과 같은 그룹의 다른 훅은 보존한다.
RETIRED = {norm(bt), norm(pi), norm(nc)}
for event in list(hooks):
    groups = hooks[event]
    if not isinstance(groups, list):
        continue
    kept_groups = []
    for g in groups:
        if not isinstance(g, dict) or not isinstance(g.get("hooks"), list):
            kept_groups.append(g)
            continue
        kept = [h for h in g["hooks"] if norm(h.get("command") if isinstance(h, dict) else None) not in RETIRED]
        if len(kept) != len(g["hooks"]):
            removed.append(event)
            if not kept:
                continue
            g["hooks"] = kept
        kept_groups.append(g)
    if kept_groups:
        hooks[event] = kept_groups
    else:
        del hooks[event]
# oh-my-claudecode 의 일반 리마인더 훅 끄기 — 키가 없을 때만 기본값을 넣고 사용자 값은 덮어쓰지 않는다.
# 주의: 리마인더만 꺼지지 않는다. OMC 의 pre-tool-use·post-tool-use 훅 전체가 서므로 skill-active-state 기록
# (persistent-mode Stop 훅이 읽는다), ultragoal deny 검사, <remember> 태그 저장도 함께 꺼진다.
# context-guard-stop 은 컨텍스트 75% 이상에서 세션당 두 번 멈춤을 막고 /compact 를 요구하는 Stop 훅이다. 자동 압축과
# 겹치는 요구라 끈다. OMC_CONTENT_RULES=1 일 때 이 훅이 하는 최종 문구 검사도 함께 꺼진다.
# 되돌리기: settings.json 에 "OMC_SKIP_HOOKS": "" 를 두면 OMC 훅이 모두 돌고, 키가 있으므로 재설치도 덮어쓰지 않는다.
d.setdefault("env", {}).setdefault("OMC_SKIP_HOOKS", "pre-tool-use,post-tool-use,context-guard-stop")
# 기존 (항상)
if ensure("UserPromptSubmit", ts + " prompt"): added.append("UPS<-timestamp")
if ensure("Stop", ts + " stop"): added.append("Stop<-timestamp")
if ensure("Stop", st): added.append("Stop<-stop-text")
# 흡수 — 항상 배선 (환경 무관하게 안전)
if ensure("UserPromptSubmit", gc): added.append("UPS<-general-continuation")
if ensure("UserPromptSubmit", dn): added.append("UPS<-delegate-nudge")
if ensure("PreToolUse", an, "Agent"): added.append("Pre<-agent-name-delivery")
if ensure("PreToolUse", vh, "Bash"): added.append("Pre<-verification-command-hygiene")
if ensure("UserPromptSubmit", hc): added.append("UPS<-handoff-checkpoint")
if ensure("PostToolUse", cg, CG_MATCH): added.append("Post<-ctrl-char-guard")
if ensure("PreCompact", ph, "*"): added.append("PreCompact<-handoff-gate")
if ensure("SessionStart", rs, "startup|resume"): added.append("SessionStart<-skill-review-status")
# 흡수 — notion 환경만
if notion:
    if ensure("PostToolUse", pa, PA_MATCH): added.append("Post<-post-action")
    if ensure("UserPromptSubmit", nr): added.append("UPS<-notion-recall")
# 주: carl-hook 은 파일만 동기화하고 자동 배선하지 않음 (APEX/CARL 사용 시 수동 배선)
state = write_private(f, json.dumps(d, indent=2, ensure_ascii=False) + "\n")
print("[install] 훅 배선:", ", ".join(added) if added else "이미 적용됨(변경 없음)")
if state == "created":
    print("[install] settings.json 신규 생성 (0600, 백업 없음)")
elif state == "unchanged":
    print("[install] settings.json 변경 없음 — 백업 생성 안 함")
if removed:
    print("[install] 소음 훅 배선 제거:", ", ".join(removed))
if changed:
    print("[install] 훅 matcher 갱신:", ", ".join(changed))
PY

/usr/bin/python3 "$REPO_DIR/scripts/install-task-nudge.py" \
  --repo "$REPO_DIR" \
  --home "$HOME"

/usr/bin/python3 "$REPO_DIR/scripts/install-backlog-drain.py" \
  --repo "$REPO_DIR" \
  --home "$HOME"
echo "[install] Backlog drain: Claude/Codex Skill + checkpoint helper"

/usr/bin/python3 "$REPO_DIR/scripts/install-pre-pr-tribunal.py" \
  --repo "$REPO_DIR" \
  --home "$HOME"
echo "[install] Pre-PR tribunal: Claude/Codex Skill + blocking hook"
echo "[주의] Codex에서 /hooks를 열어 새 tribunal hook hash를 직접 검토·신뢰하세요."

/usr/bin/python3 "$REPO_DIR/scripts/install-commit-gate.py" \
  --repo "$REPO_DIR" \
  --home "$HOME"
echo "[install] Commit gate: Claude/Codex 커밋 시점 blocking hook"
echo "[주의] Codex에서 /hooks를 열어 새 commit gate hook hash를 직접 검토·신뢰하세요."

echo "[install] Task nudge: Claude/Codex hook + active AGENTS block"
echo "[주의] Codex에서 /hooks를 열어 새 hook 또는 변경된 hash를 직접 검토·신뢰하세요."

echo ""
echo "완료. 적용: source ~/.bashrc  +  새 Claude 세션"
echo "[정보] CLAUDE.md 의 OMC 블록은 미변경, claude-config:START/END 블록만 env-aware로 관리."
echo "[주의] settings.json / .claude.json 은 호스트별 상태라 동기화 안 함."
