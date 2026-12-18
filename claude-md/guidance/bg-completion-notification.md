# Reflect BG completion notifications — BG 완료 알림 자동 반영 (수동 호출 규칙)

> 매 세션 로드되는 `claude-md/global-guidance.md`에서 분리한 상황별 지침이다. 전역 지침에는 언제 이
> 파일을 읽을지와 핵심만 남겼고, 규칙 본문의 정본은 이 파일이다.

The `<task-notification>` system-reminder that Claude Code delivers when a Bash `run_in_background=true` job completes cannot be caught by hooks (it is not persisted in the transcript). So, on receipt, reflect it into the HUD state immediately with this script:

```bash
python3 ~/.claude/scripts/bg-hud-complete.py <tool_use_id> <status>
```

- `<tool_use_id>`: the notification's `<tool-use-id>` value (e.g. `toolu_01AF...`)
- `<status>`: the `<status>` value — `completed` or `failed`
- The script finds the current `.omc/state/sessions/*/hud-state.json` automatically and marks it.

### When to call
- On **the same turn** that receives the `<task-notification>` (without a separate user request).
- If you are in the middle of other work, handle it with a parallel Bash call so the main flow is not interrupted.

### How to report
- On success, one sentence or folded naturally into the ongoing response ("BG `<id 끝 4자>` 완료 반영").
- On failure (`exit 2`), skip silently — it was already handled as stale, or the state was not updated yet.

### Scope
- Bash BG only (Agent BG is handled immediately by the SubagentStop hook).
- If one notification carries several tags, call once per tag.
