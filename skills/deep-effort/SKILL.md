---
name: deep-effort
description: Use when the user picked the deep option (깊게) for a hard task or asks for more effort on the current request ("깊게 해줘", "강도 올려서 해줘"), and on each later turn of that same task. Not for a session already at `xhigh` or `max`.
effort: xhigh
---

# Deep effort

The rest of this turn runs at `xhigh` effort. The next user message starts at the session's own level again.

1. Tell the user in one line that this task now runs at `xhigh`, then continue with the task.
2. On a later turn of the same task, invoke this skill again before the first step.
3. When the user wants the level for the whole session, tell them to open `/effort`, pick `xhigh` and press `s`. `Enter`, or typing `/effort xhigh`, saves it as the default for new sessions too.
