#!/usr/bin/env bash
# PreCompact hook: checks for a recent handoff file before compaction. Looks
# for `HANDOFF.md` (legacy default) AND any session-scoped
# `HANDOFF.<session>.md` at the project root, and uses the freshest mtime.
# If everything is stale or missing, tells the compaction summary what to keep.
# Compaction is blocked only when HANDOFF_GATE asks for it.

set -u

# 발화 하트비트. 이 훅은 handoff 가 없거나 낡았을 때만 출력하므로 "출력 없음"이
# 정상 상태다. 따라서 transcript 마커만으로는 조건 미충족과 무동작이 구분되지
# 않는다 — scripts/hook-selfcheck.py 가 이 파일의 mtime 을 발화 증거로 읽는다.
# 실패해도 훅 본연의 동작을 막지 않는다.
HEARTBEAT_DIR="${CLAUDE_HOOK_HEARTBEAT_DIR:-$HOME/.claude/hook-heartbeat}"
# 파일명은 스크립트 자신에서 도출한다. 하드코딩하면 이름을 바꿨을 때 자가진단이
# 조용히 하트비트를 못 찾고, 그게 바로 이 장치가 막으려던 실패 양식이다
# (hook-selfcheck.py 는 배선된 경로의 basename 으로 찾는다).
if mkdir -p "$HEARTBEAT_DIR" 2>/dev/null; then
  date -Iseconds > "$HEARTBEAT_DIR/$(basename "${BASH_SOURCE[0]}")" 2>/dev/null || true
fi

STALE_SECONDS=${HANDOFF_STALE_SECONDS:-600}   # 10 minutes default
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$PWD}"

mtime_of() {
  stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null
}

newest_mtime=0
newest_file=""

# Match HANDOFF.md and HANDOFF.<anything>.md at the project root.
shopt -s nullglob
for f in "$PROJECT_DIR"/HANDOFF.md "$PROJECT_DIR"/HANDOFF.*.md; do
  [ -f "$f" ] || continue
  m=$(mtime_of "$f")
  [ -z "$m" ] && continue
  if [ "$m" -gt "$newest_mtime" ]; then
    newest_mtime=$m
    newest_file=$f
  fi
done
shopt -u nullglob

needs_handoff=0
reason=""

if [ -z "$newest_file" ]; then
  needs_handoff=1
  reason="No HANDOFF.md or HANDOFF.<session>.md found at $PROJECT_DIR."
else
  now=$(date +%s)
  age=$((now - newest_mtime))
  if [ "$age" -gt "$STALE_SECONDS" ]; then
    needs_handoff=1
    base=$(basename "$newest_file")
    reason="Freshest handoff ($base) is ${age}s old (threshold ${STALE_SECONDS}s)."
  fi
fi

# HANDOFF_GATE (hook stdin carries {"trigger":"manual"|"auto", ...}):
#   warn  → default. Never block.
#   auto  → block automatic compaction, let /compact through.
#   block → always block.
# Blocking is not the default because Claude Code skips a blocked automatic compaction
# and the conversation goes on uncompacted (issue #353).
TRIGGER=$(jq -r '.trigger // "manual"' 2>/dev/null || echo manual)

if [ "$needs_handoff" -eq 1 ]; then
  mode="${HANDOFF_GATE:-warn}"
  if [ "$mode" = "auto" ]; then
    if [ "$TRIGGER" = "auto" ]; then mode=block; else mode=warn; fi
  fi
  if [ "$mode" = "block" ]; then
    # JSON output → Claude Code blocks compaction and surfaces the reason.
    printf '{"decision":"block","reason":"%s Run the /handoff slash command (or /handoff <session> for a named session) to update the handoff file so the next AI tool (Codex, Cursor, or a fresh session) can continue this work. This compaction is skipped, so once the file is updated, run /compact or leave it to a later automatic compaction."}\n' "$reason"
  else
    # Claude Code uses this stdout as instructions for the compaction summary, so it
    # says what the summary must hold rather than asking for a command.
    printf '%s In the summary, keep the current goal, the decisions made, open PR and issue numbers, and the next step.\n' "$reason"
  fi
fi

exit 0
