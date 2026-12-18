# Automatic notification for external async work — 외부 비동기 작업 자동 알림 (필수 규칙)

> 매 세션 로드되는 `claude-md/global-guidance.md`에서 분리한 상황별 지침이다. 전역 지침에는 언제 이
> 파일을 읽을지와 핵심만 남겼고, 규칙 본문의 정본은 이 파일이다.

**External async work** such as GitHub Actions, gh workflows and internal CI is not caught automatically by Claude Code's `task-notification`.

**Required action**:
The moment you promise the user "I'll let you know / report / monitor when it is done" (끝나면 알려드릴게요/보고드릴게요/모니터링할게요), you **must run** one of the following — promising and then sitting idle is a violation:

1. **Run `gh run watch <run-id> --exit-status` in the background**
   ```bash
   nohup gh run watch <RUN_ID> --exit-status > /tmp/watch.log 2>&1 &
   ```
   - This is a BG process you launched → a task-notification fires automatically when the workflow ends
   - On the turn that receives the notification, check the result immediately and report to the user
2. **A one-off schedule with the `/schedule` skill** (at a specific time or after N minutes)
   - A separate Claude session runs at the scheduled time → checks the result and notifies
3. **For local scripts, run them via Bash with `run_in_background=true`**
   - A task-notification fires automatically on exit (a mechanism that already works well)

**Forbidden**: using only ScheduleWakeup and stopping there — outside `/loop` it is absorbed by user messages and neutralized. It is not a reliable notification.

**Self-check (right before ending the response)**:
- Did I promise "I'll report the result / monitor it" (결과 알려드릴게요/모니터링할게요)?
- Does this response include one of the automation calls 1/2/3 above?
- If there is a promise without an automation call, **do not end the response**.
