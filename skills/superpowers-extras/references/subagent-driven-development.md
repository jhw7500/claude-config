## superpowers:subagent-driven-development

The budget rule itself lives in the global guidance
(`~/.claude/guidance/review-budget.md`, summarized in `~/.claude/global-guidance.md` section "리뷰·검증 예산"); this section maps it
onto this skill's loop. Where the two disagree, the budget rule wins. A scope or
budget your human partner states in the request beats both.

### Adds to setup — announce the budget

Before dispatching the first implementer, state the budget in one line: the
number of tasks, which tasks get a task review, and the fix-round cap. If you
expect to exceed it, ask before continuing — not after the overrun.

### Adds to setup and to "1. Dispatch the implementer" — plans the scripts do not expect

- The plugin's `task-brief` script finds only headings of the form `Task N`
  (any heading level) and exits with status 3 otherwise. For a plan whose
  sections use other headings (for example `## A1.`), extract each section by
  hand into the same brief path the script would use, and record that in the
  ledger.
- When the plan forbids commits, or the baseline you must review against
  includes uncommitted files that a worktree from HEAD would not contain, the
  review packages can still be kept: seed a separate scratch repository with
  hash-verified copies of the allowed files, run the tasks there, and let its
  commits define the review ranges, so the user's repository history stays
  untouched. This is a decision outside the plan text: announce it to your
  human partner in one line before acting (see "Adds to rulings" below — a
  ledger `Ruling:` line alone is not the announcement). Before the Finish step
  deletes any workspace, hand the result back: apply the scratch repository's
  final diff to the user's tree as uncommitted changes and verify the applied
  files by digest.

### ⚠ Amends an existing rule — "Review the task"

The plugin copy says:

> Never skip the task review, and never accept a report missing either verdict

**Read it as this instead:**

- **Run a task review only for high-risk tasks** — ones that touch
  permissions, a security boundary, data changes or concurrency. Every other
  task skips its task review; the final whole-branch review covers its diff.
- A task review you do run still requires both verdicts, spec compliance AND
  task quality.
- A task that skipped its task review completes with its own ledger line:
  `Task <N>: complete (commits <base7>..<head7>, review skipped: not high-risk)`
  — never `review clean`. Like the plugin's two completion lines, it marks the
  task DONE when the ledger is read back after compaction.

### ⚠ Amends an existing rule — "The fix loop"

The plugin copy says:

> The loop triggers when the review reports spec ❌, any Critical or Important
> finding, or a ⚠️ item you confirmed as a real gap.

and

> Five rounds maximum per task

**Read it as this instead:**

- **Only four kinds of finding enter the loop:** security, data integrity,
  violation of a sentence in the spec or plan, and a Critical correctness
  defect (a crash, a broken build or test, a regression of existing
  behaviour). Every other finding, Important included, goes to the ledger's
  follow-up list beside the deferred Minor findings, for the final review to
  triage; an item the final review classes as one of these four kinds enters
  its fix pass. A finding recorded on that list counts as parked with a ruling
  for the "5. Complete the task" gate, so the task may move on. Every item the
  final fix pass leaves unfixed is listed in your final message beside the
  rulings — the Finish step deletes the workspace, so an item kept only in the
  ledger would vanish unseen.
- **Never promote a Minor finding into a fix round.** The plugin already keeps
  Minor findings out of the loop; the failure seen in practice was the
  controller routing them back in.
- **One fix round per task; two only for a security or data-integrity
  defect.** The rounds 4–5 escalation therefore never happens. A defect that
  survives its cap goes to your human partner, not to another round.

### Adds to Model Selection

Default to sonnet for implementers and reviewers. Reserve opus for tasks that
need design judgment and for the final whole-branch review.

### Adds to rulings — decisions outside the plan text

The plugin has you rule on findings that conflict with the plan and ledger the
ruling. When a ruling adds verification, widens scope, or runs a command the
plan forbids, announce it to your human partner in one line before acting on
it. A ledger entry is not that announcement.

A ruling, deferral or fix spec that cites a safety net ("X still catches
this", "the CI audit reports it") must quote the location that enforces X
today — a workflow file and line, a hook, a test — not the plan or design that
will build it (global rule "판단 전 1차 출처 재확인"). When the diff states
such claims about external systems (CI, other repositories, deployed
services), list them in the scoped re-review prompt as claims to check against
those systems, as requesting-code-review's mechanism-claim list does. That
widens the re-review, so announce it in one line as above.

### Adds to the implementer brief — verification scope

The global rules "검증: 되돌리면 실패하는가" and "생성·수정 전 주변 열거" have
been seen to turn an implementer's task into an audit. Inside this loop, a
blocking defect means one of the four kinds that enter the fix loop above.

- Item 1 of "검증: 되돌리면 실패하는가" (compare against the old behaviour)
  applies only to blocking defects and to the task's core change: confirm the
  core change is detected (it fails on the old behaviour), and do not revert
  each safeguard in turn. A test that pins a guard the task touches (see
  "Adds to GREEN — minimal code" in
  [test-driven-development.md](test-driven-development.md)) is part of the core
  change. Its other items still apply.
- Trigger ② of "생성·수정 전 주변 열거" (enumerate a demonstrated defect's
  class before fixing it) applies only to blocking defects; do not seal off a
  whole defect class for a non-blocking finding. Trigger ① is unaffected.

Say so in the brief.

### Adds to "1. Dispatch the implementer" and to the plugin's resuming reference — survive a host restart

A host reboot ends a background implementer without a completion record and
wipes per-session scratch space. In one run nothing of the task survived — no
commit, no report, no downloads — because the agent kept its notes and
downloads only in the scratchpad, which also held a tool the controller had
installed there for the test suites.

- In the implementer brief: write the report file early and append to it as
  you go, move each verified external download to its final location in the
  repository as soon as it is verified, and never keep task state only in a
  temporary or scratch directory.
- When the controller installs a tool into scratch space, it saves the script
  that fetches the tool and verifies its hash outside scratch space at the same
  time.
- After an unexplained stop, before anything else: check the boot time
  (`uptime -s`) and the repository state, re-provision any scratch-installed
  tool from that saved script, then resume the same agent with a short note of
  what survived, where the runtime can continue it, rather than dispatching a
  fresh one. Resuming kept that agent's earlier findings.

### Adds — the plan header does not mandate the full loop

superpowers:writing-plans puts this header on every plan:

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task.

That line picks the execution skill. It does not make the plugin's full loop —
a review per task, five fix rounds — mandatory. The amendments above apply to a
plan that carries it exactly as they do to any other plan.
