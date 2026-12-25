---
name: deep-effort
description: Use when the deep option (깊게) was taken for a hard task, by the user or by `EFFORT_CHOICE=auto`, or the user asks for more effort on the current request ("깊게 해줘", "강도 올려서 해줘"), and on each later turn of that same task. Run `printenv CLAUDE_EFFORT` first; not for a session already at `xhigh` or `max`.
effort: xhigh
---

# Deep effort

The rest of this turn runs at `xhigh` effort. The next user message starts at the session's own level again.

1. Run `printenv CLAUDE_EFFORT` and tell the user in one line the level it prints, then continue with the task. When it does not print `xhigh`, say that a setting such as `CLAUDE_CODE_EFFORT_LEVEL` holds the level.
2. On a later turn of the same task, run `printenv CLAUDE_EFFORT` and, below `xhigh`, invoke this skill again before the first step.
3. When the user wants the level for the whole session, tell them to open `/effort`, pick `xhigh` and press `s`. `Enter`, or typing `/effort xhigh`, saves it as the default for new sessions too.
