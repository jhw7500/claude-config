---
name: pre-pr-tribunal
description: Use when an implementation branch needs an adversarial, evidence-bound review before any gh pr create attempt.
---

# Pre-PR Adversarial Tribunal

Run one controlling session and the policy-selected independent read-only reviewer roles against one Git snapshot. A pass is valid only for the bound HEAD, diff, committed policy, requested intensity, active reviewer set, and installed contract. The controlling session is the only writer. The installed CLI and its installed contract binding are authoritative; never self-install the candidate implementation or substitute source-tree code during a tribunal run.

Default mode: One user request authorizes at most one decision round (`begin` once and `finalize` once), regardless of `single` or `iterative` policy mode. Resuming an interrupted pending round completes that same round; it is not permission to start another. A natural-language request such as "심사해줘" selects this one-round workflow only. An explicit `$pre-pr-tribunal` invocation selects the same workflow and its full evidence requirements, not automatic fixes or repeated rounds. After any finalized FAIL or INCONCLUSIVE, report and stop. The one exception is an INCONCLUSIVE that the user's answer from before `begin` covers under "Approval in advance for evidence from outside equipment" in `references/round.md`. A fix, commit, or subsequent round requires a **new explicit user request** after the result is shown; a prior intensity choice or permission to run the current round is not that request, while the message that starts an unattended run is that request, as described below.

## Read the procedure first

This page holds the rules that apply at every moment. The ten steps with their commands and stop conditions are in the files below: 1 read the roles, 2 preflight, 3 announce and `begin`, 4 project contexts, 5 create views and dispatch, 6 collect and seal the reports, 7 validate and `finalize`, 8 report, push and create the PR, 9 fix, 10 re-review. A step number on this page means that step of `references/round.md`.

Find your row and read its files completely before the first action it names; a CLI command, a preview and a dispatch are such actions. When a file comes back in parts, read every part. A compaction drops the text of these files from the conversation and brings back at most this page, so after a compaction read the files of your row again before you go on, even in the middle of a step.

| What you are about to do | Read |
| --- | --- |
| Start, continue, stop or repeat a review; handle a reviewer's answer; act on a verdict: fix, commit, push, create the PR, or ask for the non-pass override | [references/round.md](references/round.md) |
| Resume or abandon a round that a stopped controller or another session left `in_progress` | [references/recovery.md](references/recovery.md) and `references/round.md`; also `references/evidence-reuse.md` when that round pins an evidence bundle, and `references/auto-run.md` when `.review/auto-runs.json` exists |
| Reuse captured evidence in a round | [references/evidence-reuse.md](references/evidence-reuse.md) and `references/round.md` |
| Run or stop the automatic mode: the user asked for "100 자동", or an unattended run records or holds an `auto-run-grant` | `references/auto-run.md` and `references/round.md` |
| Create a PR for a branch in another worktree, or write the next command after the gate refused one | [references/pr-gate.md](references/pr-gate.md), and `references/round.md` when you create the PR |

## Rules for every moment

These hold while you run no review, too.

- **Installed files:** Do not move the installed runtime or skill while a round is pending in any repository on either runtime. Updating a checkout that the installed skill or runtime links to, such as fast-forwarding it after a merge, is also such a move. Right before such a move, in the same script, run `/usr/bin/python3 -I "<folder of this skill>/scripts/live-rounds.py" home` and go on only when it exits 0. It reads every `.review` under the home directory, at any depth, and every worktree that the repositories there name; a state that it cannot read also stops it. Do not write a search of your own. When it names a folder or a repository that it could not read, show that to the user and go on only after it can be read: `exclude` takes only a `.review`. One that looks like an old test fixture also blocks until the user excludes it: show the user the paths, and after the user has approved exactly those, write them to a file, one per line, and run `live-rounds.py exclude FILE`. An excluded copy blocks again when its content changes.
- **Fetching:** Every worktree of the repository shares `refs/remotes/origin/<base>`, and a pending round is bound to the commit it held at `begin`. While any of those worktrees has an `in_progress` round on that base, do not run `git fetch origin` or a script that runs it, such as merge-then-sync: once the ref moves, that round stops at `SNAPSHOT_CHANGED`. Right before you fetch, in the same script, run the same command with `repository` instead of `home`, from a folder of that repository, and go on only when it exits 0. The one exception is the refresh that references/auto-run.md requires before the successor preview of a stopped automatic run, when the command stops at no other worktree. A moved ref also makes a finished PASS stale before its PR exists (`VERDICT_STALE`) and blocks the next round after a FAIL (`REPOSITORY_OR_BASE_CHANGED`), so if a worktree has one, tell the user before you fetch; `repository` prints the state of every worktree.
- **Another `begin`:** in default mode, any terminal verdict in this worktree's `.review`, even a `skipped` one or one from another branch, needs a fresh grant that the user approved for exactly that transition. The start of `references/round.md` says how. Before a round-1 `begin`, and before its `re-review-preview` when a terminal verdict exists, revoke any stored `intensity-grant` unless the user approved a lowering for this round, and tell the user when that removed one: `policy-preview` does not show a stored grant.
- **Approval:** never choose or infer the user's approval, whether of a lower intensity, a re-review, an override, a push, a PR or a follow-up issue. The two sections on the automatic and the unattended run say what their start already covers. Before the branch has a PR, push only after a PASS and with the user's approval of the push. An answer that meets every condition of the approval in advance in `references/round.md` is the approval of the push, of one override and of the PR for that verdict. Create a PR only with the canonical command of step 2, never inside a script.
- **Merging:** when only Reviewer B ran (the bound policy's reasons contain `single-mode-reviewer-b-only`), request both the Claude and the Codex review on that PR, and if either is missing on the head to be merged, tell the user which one before the merge.
- **Review state:** never delete or reset `.review` on your own, and never fabricate or repair a report. If `.review/auto-runs.json` exists, do not move the directory either; `references/recovery.md` says how a manual round is abandoned.
- **Reviewers:** unknown liveness of a reviewer is an integrity stop: do not dispatch a duplicate, clean its view or call `finalize`.

## Explicit automatic run (new opt-in)

Do not ask which way to run: the default is one round. **"100 자동"** (자동 수정 및 재심사, 최초 심사 포함 최대 3라운드) starts only when the user asks for it in their own words; when the announced mode is `iterative`, name this option in one sentence of the step 3 announcement. Keep automatic execution consent separate from intensity: a bare `100`, a general "진행" or "끝까지", or invoking this skill retains the default one-round boundary. When the user has asked for it, run `auto-run-preview --base "$BASE" --runtime "$RUNTIME"` and, before you record the grant, show active reviewers, the round cap, allowed blocker fixes/tests/commits, stop conditions, measured or unknown cost, and its `snapshot.initial_paths`: an automatic fix may change only those files. `off` and `single` have no automatic multi-round path.

For an explicit **"100 자동"** choice, read [references/auto-run.md](references/auto-run.md) completely before recording `auto-run-grant` or calling `begin`. That recipe replaces only the default-mode approval/stop clauses in steps 3 and 8–10 of `references/round.md` for the granted run. Each round still executes the full required sequence, closes its telemetry and preserves independent reports. Scope, report integrity, pending recovery, full-diff review and canonical PR gates remain mandatory. Existing pending/manual runs are never promoted. An installed CLI lacking these commands keeps the default boundary; changing candidate source files does not change live authority.

## Unattended run

When the user has told you to carry the current task on without asking for approval, read `~/.claude/guidance/unattended-run.md` before the next step and apply its items 5 to 8; without that file, ask as usual. That message is the new explicit user request and approval that this skill and its references ask for before a round, a blocker fix and its commit, a re-review, the push and the PR creation, within the round cap and stop conditions of that file. Where a default-mode sentence on this page or in `references/round.md` tells you to stop or ask before one of these steps, or says that an earlier or general instruction does not count, and for the stop after a PASS in step 8, this section decides; a user stop or cancel still wins. The computed floor of step 3 stays. Still run every preview, show it as information, and record each grant with the user's exact words; receipts and scope checks stay as written. It never covers an `intensity-grant` that lowers the floor, a `pr-override-grant`, abandoning a round, an automatic-run successor, a pending-round migration or a follow-up issue. A general "진행", "권장으로" or "끝까지" is not such a message.

## Progress and cancellation boundary

At each phase transition (preflight, dispatch, reviewer wait, validation, finalize, exit), report the current round, active/finished reviewer count, elapsed time, and the next stop condition without exposing peer reports. During a long reviewer or test wait, send a concise status update at least every 60 seconds using observed elapsed time; never invent a completion time. A user stop/cancel request halts new dispatch, fixes, tests, and round starts. Reconcile already-started reviewers and preserve live or uncertain handles/views under the capacity contract (`references/native-capacity.md`); clean only known-terminal exact views, drain/close telemetry with the actual outcome, and report what remains pending. A prior broad continuation instruction never overrides this cancellation boundary or the one-round limit.

## Integrity stops

Stop before `finalize` for an uncertain reviewer process, uncertain worktree identity, uncertain ownership, unsafe file type/mode, changed bytes or digest, changed snapshot, or changed contract. These are not cleanup or telemetry warnings. After interrupted canonical publication, `submit-report` may recover the older canonical bytes and return their receipt rather than accept the new stdin response. Agreement between that receipt and stored validation does not prove acceptance of the new terminal response; the step 6 input-to-receipt comparison is required even when status reports the role sealed.

## Isolation contract

<!-- isolation-contract -->
Reviewer A receives only Reviewer A's prior findings and decisions.
Reviewer B receives only Reviewer B's prior findings and decisions.
Reviewer C receives only Reviewer C's prior findings and decisions.
Do not send any peer report or peer decision to another reviewer. Reviewers may read the committed diff and run safe read-only tests, but only the controlling session writes source, decisions, reports, or verdict state.
<!-- isolation-contract-end -->

<!-- reviewer-view-contract -->
The controller creates three detached reviewer views at the exact bound HEAD. For every `$VIEW`, require `test ! -e "$VIEW/.review"` before optional B evidence projection and pass that exact path as the reviewer's dedicated cwd. When a native dispatch call such as `collaboration.spawn_agent` does not expose a cwd argument, do not fabricate a cwd field: put the exact view path in the self-contained prompt and require the reviewer to use it as every tool call's workdir after independently checking HEAD and clean status. A/C and independent B require absent `.review`; evidence B independently verifies its sole projected evidence namespace and private context. This excludes controller verdict/inbox and peer files from ordinary reviewer views. It is operational context isolation, not an OS security sandbox; a reviewer with broader filesystem access is not cryptographically confined. Cleanup removes only the clean controller-created detached views and never fabricates, resets, or deletes tribunal state.
<!-- reviewer-view-contract-end -->
