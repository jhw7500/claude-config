---
name: handoff-resume
description: Continue work from an existing repository-root HANDOFF.<session>.md checkpoint. Use when the user invokes $handoff-resume or asks to continue from a HANDOFF file.
---

# Resume a HANDOFF checkpoint

Read [the shared resume procedure](references/resume.md) from this skill's directory and follow it in the current Git checkout.

Use the session name after `$handoff-resume` as the shared procedure's `$ARGUMENTS`. A request naming `HANDOFF.<session>.md` supplies `<session>`. Use an empty argument when the user leaves out the name.
