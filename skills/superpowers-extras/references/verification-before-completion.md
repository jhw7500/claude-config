## superpowers:verification-before-completion

### Adds to The Gate Function — bind the run to its inputs

For a baseline or completion test, keep a run record: **input identity, absolute
cwd, command, expected scope/count, actual passed/failed/skipped counts, target
exit status, raw-log location, and claim limits**. Use the runner's structured
report or actual assertions, not a count of arbitrary PASS strings; a tool
without test counts needs its own success evidence.

Before launch, identify what the command actually reads: a literal revision
plus relevant dirty source, fixtures, and configuration digests. A commit SHA
alone does not describe uncommitted inputs. Record only relevant, non-secret
identity evidence, not environment or credential dumps.

While the run is active, do not edit its inputs. Finish it before editing, or
take a quiescent snapshot into a separate checkout/copy and keep writers away
from that snapshot before continuing edits elsewhere. For a pre-change
baseline, pin the pre-change inputs, not the edited candidate. A worktree or
commit name does not itself prevent writes. An observed input change
invalidates baseline/regression attribution; equal start/end digests do not
exclude an intervening change and restore.

Make that separation the default for a long completion run: copy the inputs to
a fixed location at launch (the tree without `.git`), run there, and record the
copy's digest in the run log. Waiting is when the edit happens, and repeating
the rule louder does not stop it; a start/end digest comparison only reveals the
wasted run afterwards, while the launch-time copy removes it.

Gate directory entry before the runner. Capture the target process's exit
status before formatting output; retain the raw log and read the actual
summary as well. A pipeline-wide status is not necessarily the target status.
The existing Instrument Check below governs skipped or unexecuted checks.

**The directory gate covers read-only lookups too.** The capture example below
notes that `cd target && setup; test` does not gate the test. The same holds
for an inspection such as `cd "$G" && echo ...; git branch -vv; git log ...`:
after a failed `cd`, every `;`-separated command runs in the session's own
directory and prints its results under headings meant for the other tree. For
inspections of another tree, name the target on each command (for git, its
`-C <path>` option) or run the group in a subshell that exits when the `cd`
fails, rather than relying on the ambient working directory.

**The outer channel reports the wrapper, not the target.** A background job
wrapped as `{ cmd; echo "EXIT=$?"; } > log` exits 0 whatever `cmd` returned, so
the harness's completion notice says "exit code 0" while the log holds
`10 failed` and `EXIT=1`. Any layer inserted between a check and its reporting
channel can replace the check's status with its own (the Instrument Check's
wrapper bullet below says the same of wait and watch commands). End such a
wrapper with `rc=$?; echo "EXIT=$rc"; exit "$rc"` so both channels agree, and
before treating a background run as passed, open the log and read its recorded
`EXIT=` line and summary — never the outer notice alone. This check cannot
protect you when the log was written by a different invocation than the one
whose status you read, or when the wrapper's own redirection failed: print the
log path and the target's status on one line outside the redirection, as the
capture example below does, and confirm the log's timestamp belongs to this run.

**A document under review is an input of that review.** The rule against
editing inputs during a run covers documents being verified by agents, not only
test runs: when the first reviewer's fixes are applied while others are still
reading the same file, their reports carry line numbers that no longer match,
and one of them may read a half-updated document. Hold all fixes until every
reviewer of that file is terminal, or give each reviewer a frozen copy and
apply fixes to the live file. Ask reviewers to quote the sentence they judge,
never only a line number.

**Rebuild a run's inputs from their recorded source paths.** A file name in a
scratch directory does not identify its source: a re-run that looks each file
up by basename can copy an unrelated tracked file with the same name. Record
source-to-destination mappings in the log of the first run, rebuild from the
recorded source path of each file, and compare the rebuilt input with the
original input (digest) before running.

**Two runs that agree prove nothing until the output shows they read different
inputs.** A checker copied next to backup files still reads the originals when
it holds an absolute input directory in a variable, and the matching outputs
then look like "no new findings". Before a baseline run, grep the checker for
its input paths and pass the input directory as an argument; print a digest or
line count of each input in the checker's own output, and compare that first.

**A cached build makes a repeated run measure less.** Diagnostics such as
compiler warnings are emitted only for units that are actually compiled, so the
second run of an incremental build reports zero warnings for a tree that has
several. To compare diagnostics before and after a change, take the baseline
from a clean build of the pre-change revision in a separate detached checkout,
not from a re-run. Results a runner caches are silenced the same way — some
test runners replay or skip unchanged tests and report them as cached or
up to date — so for test counts too, confirm from the log that the tests
actually executed in this run. A separate baseline checkout also keeps the rule
above against editing a running input.

**"It builds from the tracked sources" needs a clean-room build.** A build in
the working tree is contaminated by untracked files and incremental state, may
report that nothing needed doing, and can overwrite an existing artifact that
may be the deployed one. Export only the tracked files of the revision (for
example a `git archive` of `HEAD` unpacked into a scratch directory), build
there, and compare the artifact's content identifier (a kernel module's
`srcversion`, or a hash) with the existing artifact. A match supports "the
tracked sources reproduce this binary"; a mismatch is itself a finding.

### Bash capture example

Set `verification_cwd` to the intended absolute isolated checkout and
`verification_log` to a fresh private log file's absolute path. Substitute the
project's real test command. This captures execution, not a semantic PASS
verdict; inspect the full log and expected/actual checks afterward.
Keep the log outside runner-managed cleanup paths. Log validation or readback
failure returns 125 with `capture_error`; `verifier_exit` still reports the
target status. Otherwise the wrapper returns the target status. These checks
detect missing/invalid logs, not same-user tampering or in-place truncation.

```bash
(
    cd -- "$verification_cwd" || exit
    export -n verification_log
    if bash tests/check.sh >"$verification_log" 2>&1; then
        verification_rc=0
    else
        verification_rc=$?
    fi
    printf 'log=%s verifier_exit=%s\n' "$verification_log" "$verification_rc"
    if [[ ! -f "$verification_log" || -L "$verification_log" ||
          ! -O "$verification_log" || ! -r "$verification_log" ]] ||
       ! tail -n 30 -- "$verification_log"; then
        printf 'capture_error=raw_log_unavailable verifier_exit=%s\n' "$verification_rc" >&2
        exit 125
    fi
    exit "$verification_rc"
)
```

`cd target && setup; test` does not gate the test: the semicolon allows it to
run from the old directory after a failed `cd`. Keep the exit guard even when
the happy-path directory exists. This procedure grants no permission to
modify a shared checkout, reset production, install, or publish.

### New section — The Instrument Check

A "good" result — pass, clean, blocked, absent, none found — is evidence only
once you know the instrument **could have produced the opposite result**. If it
could not, what you have is not evidence; it is a verification gap in the shape
of one.

Ask before reporting it:

- **Negative assertions** ("blocked", "rejected", "no leak") need a positive
  control — see the pattern below.
- **Revert/mutation pairs** are two-sided. Read both arms: a claimed change
  detector that stays green on mutation leaves that change unproved. Report
  preservation guards separately; their pass in both arms is expected.
- **Absence** is scoped to the channels you actually searched. Enumerate where
  the system persists output (logs, build artifacts, check-run output, API,
  attachments) before promoting "I did not find it" to "it does not exist" — a
  wrong absence claim also spawns work to fix a defect that isn't there.
- **A capped command hides what it dropped.** `head -N`, `cut` or a `--limit`
  turns "not shown" into "not present" unless the command reports what it
  dropped: print the total count or a "+N more" marker beside the capped
  output. A group whose line count equals the cap is unread, not negative.
- **A path-scoped predicate answers only for the exact path you gave it.**
  `git check-ignore`, `git check-attr`, permission checks and path-matching
  linters report on their argument, not on what lies beneath it. A negative
  answer for an ancestor directory is not a negative answer for its contents:
  a rule in a nested `.gitignore` can ignore every file below while the
  ancestor itself is reported as not ignored. Query the exact path you are
  about to rely on; when a directory's contents are the subject, enumerate the
  concrete paths (the tool's `--stdin` form takes a list where it has one).
- **Multi-consumer artifacts** (specs, schemas, config, interface definitions)
  verify against the STRICTEST consumer. A lenient parser hides defects while
  passing them: passes accumulate, confidence grows, and the gap grows with it.
  Pick the tool that rejects best, not the one that passes easiest — and if only
  a lenient one exists, say so when you report.
- **A new checker's first result may be about the checker.** A positive result
  such as "everything fails" needs a control too: before reporting it, run the
  new checker on a known-good baseline, such as the previous edition that was
  already accepted. The same pattern on the baseline means the checker's
  assumption is wrong, not the target — a uniform +1 on every entry was the
  checker equating a PDF's page index with the printed page number. When
  comparing revisions, run the same check on the previous edition side by side
  and judge only the differences.
- **A check that was skipped reports the same colour as a check that passed.**
  Before citing CI — or any gate — as evidence that something builds or passes,
  read what the job actually *executed*. A build job that skips on an
  architecture mismatch and still exits 0 is reporting "I did not try", not "it
  builds"; the real failure then rides through merge after merge with nothing
  anywhere showing red. "The pipeline is green" supports a completion claim only
  once you have seen the step run.
- **A check that turned green may have stopped looking.** When a change turns
  a red check green, run the check once more on a copy that puts the fixed
  code back where the check actually looks. If that copy is green too, the
  code is fixed; if it is red, the change only moved the code out of the
  check's scope — an analyzer that follows only what is reachable from a
  file's top level never reads code moved into a library function. Record this
  control in the same place as the pass report.
- **Silence is the failure mode of a broken instrument, not a neutral result.**
  A filter, poller or query that is misconfigured produces exactly the output of
  a correct one that found nothing. Before you read "no matches yet" as
  information about the world, confirm the instrument can currently produce a
  match — see "Watchers, pollers and filters" below.
- **A wrapper's exit status is not its subject's status.** A wait or watch
  command that exits 0 may mean "I finished watching" or "the gating subset
  passed", not "every item passed" — its own printed table can list failures in
  the same output. After any wait/watch, re-read the per-item states and assert
  that every item passed, or was skipped for a reason you have confirmed (see
  the skipped-check bullet above — a skip is not a pass). When an
  item is not green, name its cause only from the most authoritative channel:
  structured run/job state over the rendered summary (`cancelled` is not
  `failed`), stored artifacts over log text.
- **A derived copy cannot show what the original changed.** A diff between
  translations, summaries or converted copies of a document does not establish
  what changed in the canonical source — a change can sit in the original's body
  and appear only as a revision-history line in the translation. Declare the
  canonical version first, diff canonical against canonical, use derived diffs
  as hints, and verify each revision-history item in the canonical body.
  Without the canonical previous version, say so instead of stating "only N
  changes".
- **A comparison that can pass on empty input has compared nothing.** When a
  comparison goes through an extraction step — a section dumped by a tool and
  piped into a hash — an extractor that cannot read the input yields nothing,
  and both sides hash as the hash of empty input: "identical". Print how many
  bytes or records each side produced on the same line as the verdict, and run
  a self-comparison plus a known-different pair before trusting "identical".
  Treat the hash of empty input as a stop sign. Write a sentence about a diff
  only with the diff output on screen, not from the summary of an earlier run.
- **Text extracted from a document is one channel, not the document.** Text in
  figures, drawings and scanned regions is often absent from the text layer, and
  extraction order is not spatial layout. A claim about what a figure shows — a
  value inside a drawing, which arrow a label sits next to — needs a rendered
  view of that page: render the single page to an image and look. A search miss
  in the text layer means "not in this channel".
- **Identifiers in a generated artifact need an existence oracle.** Rendering,
  link and internal-consistency checks all pass for a version, tag, issue or PR
  number, or path that does not exist. Check such identifiers against a source
  that says whether they exist (a changelog section, the tag list, the issue
  tracker, the filesystem). When the data is layered — a preserved base plus
  newer augmentation layers — also diff whether a newer layer reverses an
  explicit decision recorded in the base; the newest layer is not automatically
  the most accurate.
- **A query you just wrote is part of the instrument.** This extends the
  "Silence" bullet above from monitoring loops to one-off queries. Before you
  read an empty or negative result from a new filter, extraction or status
  query, run it once against an item you already know matches — a run whose
  outcome you have seen, a comment you know is present — and keep that item in
  the query as a standing control; matching the wrong field (the message, when
  the marker lives in the title) otherwise returns a clean-looking "nothing".
  Where the query decides "finished", also run it against an item you know is
  still in progress, which must not pass: a bot's in-progress status comment
  counted as a finished review is a false "done" that a positive control cannot
  catch. A summary that collapses rows by name — one row per check across
  reruns — answers a different question from "what did this run do"; read the
  specific run.
- **A counter needs an input whose count you know.** A count can be wrong in
  either direction while looking like data. A syscall trace logs one failed
  `execve` per `PATH` entry before the successful one, so counting `execve`
  lines counts attempts, not processes: count only the calls that returned 0.
  An option that silently narrows the range makes a history tally read near
  zero: `journalctl -k` also applies `-b`, the last boot only. Before a number
  leaves the session, run the counter on a command with a known number of
  events; in a history tally, print the events you already know as a control
  line (expected N, actual M), and do not interpret the table when the control
  does not match.
- **A comparison rule needs near-miss negatives.** Before a rule that decides
  "this is the same document or output" goes into a skill, a test or a commit,
  cross-check it two by two: two known-matching pairs must pass, and two
  crossed pairs that differ by a small edit must fail. A containment check
  passes a version that only adds text — an old sentence can be a substring of
  its revision — so prefer equality of normalized content when sameness is the
  goal. A checker that fails its own matching pairs is measuring its
  normalization, not the target. (The containment rule under
  test-driven-development is the same trap inside a test.)
- **A conditionally computed indicator is silent when its branch did not
  run.** A safety flag or warning computed inside a branch (only when some slot
  has a manual setting, for example) says nothing under a configuration that
  skips the branch, and "no warning" then looks exactly like "safe". Before
  citing such an indicator, trace back to the condition that enters the block
  computing it and evaluate that condition against the configuration you will
  actually run. If the block does not run, the indicator is absent, not
  passing: replace it with an independent indicator from another layer.

### Adds to Key Patterns — negative results

**Negative results ("blocked", "rejected", "not reachable"):**
```
✅ Same probe lands against the unhardened variant → THEN assert it is blocked here
❌ "The probe came back rejected, so the defense works"
```
Without a positive control, "blocked" and "never arrived" are
indistinguishable — a malformed payload gets credited to a defense that was
never exercised. Pair every "blocked" claim with either the same payload
succeeding somewhere, or proof it reaches the code path at all.

**A feature A/B test needs the feature to have operated in the control run.**
A control run that only shows the path is alive ("reception is not zero") is
not a control for the feature: when the peer does not permit the feature in
negotiation it never operates, and both arms give the same result. Add the
feature's activity indicator — a counter, a flag, the negotiation result —
being non-zero to the control run's gate; when it is zero, do not run the A/B
and find out why first. Measure prediction inputs such as limits and
thresholds under the test conditions before using them, instead of taking
upper bounds from reading the code.

### Adds to Key Patterns — mutation loops

A mutation step is two operations, and only the first can fail quietly. Split
them and gate the second:

1. **Inject** — apply the mutation.
2. **Assert the injection** — the file/state actually changed, *and* changed in
   the intended place.
3. **Measure** — only now run the check and read its result.

Both halves of step 2 are load-bearing, because there are two distinct ways to
end up measuring nothing:

- **No-op injection.** The edit never landed — a shell substitution died on a
  delimiter collision, a pattern did not match, a write went to the wrong path.
  The subsequent "unchanged" reading is a fact about your tooling, not about the
  subject. Use a substitution tool with no delimiter ambiguity (a real string
  `replace` in a scripting language) rather than a one-line shell substitution,
  and treat a failed injection assertion as an **error**, never as a pass.
- **Wrong-target injection.** The edit landed, the "something changed"
  assertion passed, and it changed a different line — a near-identical sibling
  earlier in the file, matched by a first-occurrence replace. Assert in both
  directions: the intended site now has its new form, *and* the structurally
  similar neighbours are untouched (compare their count and content before and
  after). Where several similar lines exist, anchor the pattern on a value
  unique to the target instead of relying on first-occurrence.

Two more ways to measure nothing sit between steps 2 and 3: the mutation is in
place, but the measurement does not run it.

- **Unreached injection.** The edit landed at the intended site and the
  assertion passed, but the test never executes that site — its fixture takes
  another branch. A surviving mutant then looks exactly like "the test misses
  the defect". Before reporting a survivor as a test gap, show that the site
  runs under that test: in the same isolated copy the mutation runs in (never a
  shared or deployed tree), put a temporary failure (a raise or abort) at the
  site, confirm the test blows up, then restore the site.
- **Reverted injection.** The mutation was in place once, but a later step
  restored the file — typically to prepare the next mutation in the same
  scratch copy — and a re-run then measures the unmutated code. A green result
  looks exactly like a mutation the tests cannot catch. Re-apply each mutation
  in the same command that measures it, and print the mutated line (or a digest
  of the mutated file) in the same output as the test result.

Knowing this rule is not the same as running it: this trap has recurred in
projects that had already written it down.

**Restore so that the build sees the restore.** A restore that brings back the
original's old modification time (copying with preserved timestamps, some
archive extracts) lets a timestamp-based incremental build treat the object
built from the mutation as newer than the restored source, so the mutation
stays in the binary that later tests run. Restore in a way that updates the
timestamp, and in an incremental build confirm the outputs were rebuilt after
the restore (or build clean). A matching source digest proves the input only,
not what the measurement executes.

**Applies to any scripted mutation of a structured document, too.** After a
script edits Markdown, HTML, JSON or config, verifying that the new text is
present does not verify the edit. Assert the whole-file invariants the mutation
must *not* change — element/section/heading counts, tag balance, absence of
escape artefacts such as a literal `\1` from a mishandled backreference — and
render or re-parse the artifact once after the session's first scripted edit.
"New content is present" and "nothing that should be unchanged changed" are
different claims; only the second one catches a structural break, which
otherwise ships repeatedly because every content-level check keeps passing.

**An injection guard that fails silently costs a round trip per miss.** A bare
`assert s.count(old) == 1` stops a bad write — good — but prints only
`AssertionError`, so you cannot tell 0 from 3, or which bytes differed, without
another run. Make every injection assertion print what it measured and a short
excerpt (`c = s.count(old); assert c == 1, (c, old[:60])`), and when replacing
a long block, anchor on its boundaries (the function header and the first line
after the body) instead of reproducing the body verbatim from memory — that is
where the miscounts come from. Size the failure output of the tests you write
around the mutation the same way: a failing `assertRegex` or `assertIn` embeds
its whole subject in the message, so against a large text one miss floods the
tool result and the harness truncates it. Assert
`re.search(pattern, text, re.M)` with a
short message instead, and remember that `^` never matches past the first line
without `re.M`. The failure output is part of the instrument: size it to the
channel that has to carry it.

**A scripted edit across several files is only as atomic as its write order.**
Resolve and assert every anchor in every file before writing any of them, and
prefer exact strings read from the file over regexes for anchors that may wrap
across lines or nest. Have the script print one `written: <path>` line per file
it writes. When a run aborts midway, the first diagnostic is the list of files
already written — not the anchor that failed — because the tree may now be
partially edited.

### Adds to Key Patterns — cause, effect and timing

**Post-state is not evidence of causation.** "I ran the command and then read
the expected value" does not establish that the command produced it — another
path may have set the same field first, and the command may be a no-op that
returns success. To claim an effect, show the state that *would have been
different*: put the system into a state that differs from the expected one (or
find it there), run the target operation alone, and compare before and after.
Running against a system already in the expected state cannot distinguish
success from no-op, and a diagnosis built on that reading will survive review
and merge before anything contradicts it.

**Current location is not provenance.** Ref containment or file presence says
where an artifact is now, not how it got there; before stating
"X came from / was pushed via Y", read each candidate source's event log
(git reflog commit/reset/fetch entries, audit logs), and mark the route as an
estimate until you have.

**Then wait for the consumer, not for the command.** After reverting or
changing a setting, the evidence is not the file's contents — it is the
consumer having acted on it again. A daemon in a settle-sleep or backoff window
will still report the old behaviour seconds after a successful write. Poll
until the observable condition changes, or wait past the consumer's known tick
and backoff ceiling; a single read taken sooner reads as a failed revert.

**"Applied" is a statement about one instant.** A value written to a shared
control surface — sysfs knobs, cgroup limits, sysctl, firewall rules, scheduler
settings — stays applied only while every other writer agrees. Before claiming
it holds, read it back now; enumerate the other writers of that surface
(daemons, hooks, timers, configuration that names the knob) and stop them or
state why they will not write; then re-check after a delay, or run a guard that
compares the live value with the target and raises on drift. A logger that
records the value without comparing it is observation, not a check. Until those
steps are done, report "applied at T, persistence unverified".

**Read a write back through a path that cannot be stale.** A read-back is
evidence about the write only if it cannot be served from a cache filled before
the write. Read through the same principal and client, or fetch the created
resource by the identifier the write returned, and look at the response's cache
headers before treating a stale listing as a missing write — an
unauthenticated or differently cached list can lag by its cache lifetime.

**Identifiers the system issues are query results, not values.** Any handle the
subject can re-issue — network ids, PIDs, session handles, row ids — must be
looked up again after every operation that could regenerate it. A scenario
script that pins an id captured at startup will, after an intervening
reconfigure, act on the wrong object; the resulting legitimate failure then
invalidates the whole run while looking like a real reproduction. Resolve by
stable name at the point of use. Relatedly, pin environment-dependent branches
(signal strength, timing races, scheduler order) to a deterministic
configuration for the duration of the test rather than letting the environment
choose.

**A failure that appears beside a change is attributed by a matrix, not by one
re-run.** "My change broke it" and "it was already broken" are both confident
answers a single re-run can produce. Vary two axes independently — source
version (original / changed) and scope (the single test / its file / the whole
suite). First, because it is the cheapest check, look for any call path from
the changed code to the failing test at all. Read the failing cell's output
before running anything again; unless it already shows a deterministic cause,
repeat that cell once. That repeat is a measurement — it is how you establish
whether the failure is deterministic — not the retry that systematic-debugging's
"Before re-running a failed job or command" rule forbids. Record which cells
you ran; a cell that was never run is evidence for neither answer.

**A multi-step verification script stops at the first step whose target did
not move.** After each step, print that step's premises in the same output —
for a restarted unit: whether it is active, its result, the time of its last
update — and stop at once on a mismatch; a script that continues prints the
previous run's record as its "result". Before a verification that restarts
a unit repeatedly, query the unit's start rate limit (systemd's `StartLimit*`
settings) and plan within it: a restart refused by that limit looks like a
product defect until the unit's own log is read.

### Adds to Key Patterns — the instrument is your own tooling

**Your control path must not run over the system under test.** When verifying a
remote or embedded target, the channel you observe through has to be independent
of what you are exercising. Driving the test over the same interface it
disrupts (roaming, link switching, service restarts) turns the subject's correct
behaviour into a tool failure, and you cannot tell the two apart. Move the
control channel to a separate physical path, and keep exactly one multiplexed
session rather than several parallel ones. (Practical trap: a multiplexed
session's control socket is a Unix socket bound by a ~108-byte path limit — use
a short directory plus a hashed name, not a long scratch path.)

**Watchers, pollers and filters need a positive control before you trust their
silence.** Arm any monitoring loop with a query that must match something that
already exists — briefly move the baseline back so one known event is returned,
confirm it, then restore the real baseline. Two further rules for the loop
itself: do not discard the query's stderr (a syntax error, an auth failure or an
API change all become indistinguishable from "no matches" once stderr goes to
`/dev/null`), and escalate a run of non-zero exits into an explicit
`QUERY BROKEN` signal rather than letting it look like patience. A loop that
prints "armed" is not a loop that works — "armed" is produced by whichever
statements *did* succeed.

**Arm the loop against the current state, inside the script.** Before the loop
starts, run the watcher's parse once against the state as it is now and abort
unless it prints a valid state. Inside the loop, count parse failures apart
from "not yet" and end with `QUERY BROKEN` after a few consecutive failures;
never fold them into the branch that keeps waiting. Keep the parser in its own
script file rather than inline `-c` code with nested quoting. One watcher's
inline Python put a backslash inside an f-string expression, a syntax error on
Python 3.10, and discarded stderr: every poll printed EMPTY, the loop read
EMPTY as "keep waiting", and it was still waiting 19 minutes in, although the
watched round had ended within about 15 and the loop would have run to its
90-minute cap.

**A detection filter is part of the instrument.** An anchored pattern
(`grep -E '^FAIL'`) over a merged `2>&1` stream is unreliable: stdout and
stderr are buffered differently, so a failure marker can land mid-line after a
partial line from the other stream and never match at line start. Preserve the
process exit status and prefer separate streams or structured result records.
An unanchored match is only a diagnostic hint: quoted markers and test input can
also match, so verify the marker's provenance before counting failures. If two
runs of unchanged source produce different failure counts, suspect the filter
before you call the subject flaky.

**Compare two runs by their labels, not their counts.** When a baseline and a
completion run are compared through such a filter, subtracting PASS or FAIL
counts and matching the expected delta inherits every interleaving artefact.
Sort and diff the two runs' sets of test labels instead: added labels point at
new assertions, removed labels at removed ones, and every other difference must
be explained — usually as stream interleaving — before the comparison counts.
A set diff collapses duplicate labels and cannot see an assertion that kept its
label, so it is not a count of changed assertions; when you write a figure from
it, name the method (see "Copy evidence from the call that produced it"
below). Where you can, send stderr to its own file for the run.

**A completion probe must answer on one channel with an explicit state.**
`grep -c` prints `0` *and* exits 1 when nothing matches, so a probe written as
`$(grep -c PATTERN log || echo 0)` yields two lines (`0`, `0`), and a `!= 0`
comparison reads a still-running job as finished. Make the probe print exactly
one token per outcome and compare against that token — MATCH, NO_MATCH, and
ERROR for an unreadable input (grep's exit statuses 0, 1 and 2) — so that "no
result yet" never folds into "could not tell".

**Timestamps are observations, not estimates.** Never write a time into a file,
a checkpoint or a `since`/baseline filter from a mental estimate of elapsed
time. Read it — `date -u`, or the `created_at` of the actual event you are
anchoring to. A baseline set a few minutes into the future does not error; it
silently matches nothing forever, and its silence is indistinguishable from "no
events yet". When starting a time-filtered watch, print the baseline and the
current time together and validate baseline <= now using parsed timestamps.
Also verify the event source's clock and time precision; this check alone does
not establish that a cross-host timestamp is comparable.

**Verify the thing that runs, in the shape it runs in.** For a generated
command sequence that manipulates system state (`ip`, `nft`, `sysctl`, a
shell pipeline assembled at runtime), testing its `awk`/`sed` fragments against
hand-written input verifies the text processing and nothing else — not the
tool's real output format, not ordering semantics, not exit-status propagation.
Execute the sequence in an authorized disposable environment with a before/after
dump. Namespace creation depends on host policy and available capabilities;
`unshare -rn` is not universally available to an unprivileged user. Verify the
required user/network namespace support first. If unavailable, report that
verification gap or use an already-authorized test environment; do not silently
elevate privileges. Run
both arms: once where it must succeed, and once where a step must fail, to prove
the failure actually surfaces. A trailing conditional at the end of a generated
sequence will otherwise mask every step's exit status.

**A command form written into prose is a function over shell grammar.** When
guidance prescribes a shell idiom around a placeholder (a `<command> 2>&1 |
tail` excerpt, a wrapper, a redirection pattern), enumerate the shapes the
placeholder can take — a simple command, an `&&` or `;` list (only its last
element feeds the pipe), a command that contains its own pipeline (whose status
`pipefail` changes), a subshell, a consumer that exits early — and run the form
on each through the same executor the reader will use before publishing it;
pin each shape in a test. A form measured on one example is verified for that
example only, and every review round will find the next shape it breaks.

**Before/after dumps must be captured the same way.** When you diff rendered
text from before and after a change to show that only the intended edit
changed, load both captures fresh through the same procedure (no navigation
state carried over between them), expand collapsed, tabbed and lazily rendered
content explicitly before capturing — the body of a collapsed `<details>` is
absent from `innerText` — and cross-check any "disappeared" section with an
independent count such as element counts. A large swing in dump size points at
the instrument first.

### Adds to Key Patterns — the claim's scope is the evidence's scope

**A response-code claim is limited by reachability.** Enumerate emitters, trace
the receiving entry point to each, and account for earlier returns of the same
code. An "unreachable" test or comment narrows the claim rather than proving
it. Ask reviewers to verify reachability, not branch presence.

**Report a guard's coverage as the mutation classes you ran.** One red mutation
is a fact about that mutation, not the guard's coverage. Write which classes
you actually tried and how many runs went red out of how many (red in 16 of 19
runs is probabilistic detection, not "catches"); keep structural detection (the
evidence cannot be produced) apart from
timing-dependent detection (a scheduling race) instead of joining them under
one verb such as "catches"; and name the classes you did not try as "not
covered" — silence reads as a coverage claim.

**Classify a check by the defects it catches, not by how "real" it is.** A
static source check that counts a repeated declaration catches the omission
that compiling and running cannot (three of four tables updated, every type
valid); a runtime test catches what text inspection cannot. When you summarise
verification — above all in a document leaving the team — state each item's
method (runtime, fixture, static source check) and what it cannot catch, and
carry the source test's own stated limits into the summary. A pass count
without the method erases the kind of coverage.

**A number quoted as a limit must say what kind of number it is.** Before
calling a value a limit, establish whether it is a measured physical limit, a
currently configured value, or a specification ceiling — values inside a
calculation are usually configuration, and a calculation does not verify its
own inputs. Keep the source's "estimated", "current setting" or "unconfirmed"
qualifiers in every summary: a summary more confident than its source is itself
a defect, and it is costliest once it reaches a public artifact.

**Count the population before changing what the code accepts.** One sample can
be consistent with a format without implying it. Before widening or tightening
a validation rule because of an observed identifier or value, collect the
population that is one cheap call away (a list call, the existing records) and
test the inferred alphabet or shape against it. A single-sample inference can
go into notes as a guess; it should not drive a code change.

**"Not tested" describes a claim's status, not its accuracy.** Before filing a
prediction under "needs hardware we do not have", find the code that enforces
the predicted behaviour and ask whether the mechanism can be exercised on the
hardware that is available, in either direction. A hedge and a "not tested"
label do not make a prediction safe to publish.

**A test of one block supports a sentence about that block.** When several
loops share state and you tested one of them in isolation, the result supports
"this block behaves so", not "the system continues so": first check what the
other loops do in the same state, by asking whether the same failure also
makes their conditions true. A reviewer's "rare path" grade is a hypothesis
unless the frequency was measured; when it is an estimate, run that path once
before merging.

**"Nothing changed in state X" is a claim about every changed path reachable
in X.** Before answering it, take the question's scope as the whole series of
changes, not the last one; count the changed lines in the branches specific to
X; count separately the changed paths that do not test for X at all; and
report the series-wide scope, the X-only count and the unconditional-path
count separately. Zero changed lines in the X-only branch says nothing about
common paths that also run in X.

**An approval of "all of it" is valid only when the list is all of it.**
Before answering a delete or clean-up request, decide where you counted: the
target's siblings (other repositories on the same server, submodules), its
facets (files, commit messages, branch and tag names), and the baseline range
(only what was added, or the whole history). Report the range you counted
together with the range you did not, and count a narrow pattern (a unique
marker) and a broad one separately to see the difference.

**The tests of the changed files are a subset of the checkers that read the
change.** Repository-wide convention checks cannot be found from the list of
changed files; find them by what you added (a log call, for example) and
include them in the targeted run. When the project guidance names its quick
tests, read that list as written and match it line by line against what you
ran, instead of substituting your own selection of "related" tests;
enumerating the tests that read the changed file and running all but the heavy
ones is cheap. For a new log or output call, follow the output channel the
file already uses.

**A comparison is only as good as the claim that the reference is the right
one.** Before comparing against a reference, tie the reference to the target
with independent identifiers: version strings, hashes of files that survive on
the target. List every build tree and every place outputs are kept (work
directory, cache, deployed images) before reporting that no matching output
exists, and treat a pattern seen in two cases as a hypothesis: look for a case
that should break it.

**Verification attaches to a revision round, not to the deliverable.** Before
saying a deliverable is done, ask whether anything was edited after its last
independent verification; if so, run verification once more on that diff
alone. A document that passed is unverified by exactly what was edited since.
Before writing "there is none", fix the search scope and look. Take an
instruction to remove something as a class, not a word, and put reworded forms
into the search: zero hits for a forbidden word says only that the word is
gone.

**An item you removed can live on in text that does not name it.** A stated
count ("six servers"), a numbered order or a summary of the list it was in can
stay wrong after every mention of the name is gone. Look for such statements in
every document that describes the list, read each against the list as it now
stands, and correct it before you report the item as removed.

### Adds to Key Patterns — changing a dependency pin

**"Bump the version" is a string change only if the interface did not move.**
Before changing a reference to a shared workflow, library or API client,
extract the interface difference between the old and new versions: inputs that
became required, inputs removed or renamed, and configuration keys added. Any
of these makes the change a migration — tell the requester, and list the
decisions it carries (for example whether a newly added option should be on)
instead of choosing them silently.

### Adds to a new section — Order of operations

**Never build the claim and the evidence in the same atomic step.** Run the
verification, read its output, *then* write the artifact that asserts it.
Bundling a mutation/verification arm together with the commit, push or comment
that describes its result means the claim is fixed before the result exists —
and when the arm silently produces nothing, the assertion is already pushed
before you learn it has no basis. `set -e` does not save you here: a
must-fail arm has to tolerate a non-zero exit (`|| true`), so the script sails
past the case where the expected failure did not happen.

Two rules make this safe:

- Assert the expected failure explicitly (`grep -q 'FAIL <marker>' || exit 1`)
  so the verification step itself halts the script.
- Capture logs defensively — `LC_ALL=C grep -a` — because a capture that turns
  out not to be valid text reads as an empty arm, which reads as success.

**A verification you have launched is not one you have read.** Before writing a
figure or claim into an issue, PR, commit message or document, ask whether a
check of that same claim is still running — a background agent, a CI job, a
re-measurement. If one is, hold the artifact until its result is in. If you
cannot hold it, leave the claim out or mark it as still being reproduced, and
come back to settle it when the result arrives. The launched check feels like
confirmation, but until it finishes the claim is exactly as unverified as one
nobody checked.

This is the persistence half of the same rule that keeps unverified inferences
out of commit messages, docs and issues: once a claim is in a durable artifact
its provenance is laundered, and later readers will not re-derive it.

**Copy evidence from the call that produced it.** Every number and every
command string written into a durable record — a commit's Validation field, a
PR body, a report — is copied from the tool call and the output line that
produced it, reopened at the moment of writing. Do not retype a command from
memory, substitute a different command that gives the same answer, or convert
a figure from another tally (assertion calls versus label-set diff lines). If
two methods count the same thing, read both from their outputs and explain the
difference in words. A reconstructed figure that sits next to a reproducible
method is the first thing a reviewer refutes.

**A helper inside a recorded command must end on its own.** Other shells may
make `$!` name an exited launcher, so `kill` misses the real process. Make the
helper finite, such as `bash -c 'sleep 3; sleep 3' & <test command>; wait`, not
an endless loop plus a kill. Run the exact command in every intended shell
mode, including interactive job-control when reviewers may use it, and confirm
no started process remains.

**Make an irreversible step depend on the check that allows it.** Never put a
cleanup, deletion or release in the same unconditional script as the check
that decides whether it is allowed. Run the check, read its result, and only
then run the destructive step — or gate it explicitly on the check's success.
A script that prints a mismatch and then cleans up anyway has destroyed the
state a cheap retry needed.

**An evidence record frozen ahead of execution is re-checked at execution
time.** When a commit message is prepared and frozen before the step that uses
it (bound into an approval plan, or fixed by a pre-commit review), re-read its
validation claims against the newest verification immediately before
executing. If newer verification exists or a claim no longer holds, prepare it
again rather than executing it as approved: approval of the bytes is not
approval of their continued accuracy.

### Adds to the evidence table

| Claim | Required evidence | NOT evidence |
|---|---|---|
| Attack/edge case blocked | Same probe shown landing somewhere (positive control) | The probe returned a rejection |
| Spec/schema file valid | Strictest available consumer accepts it | One lenient runtime parsed it |
| Feature absent from a system | The channels you searched, enumerated | "I grepped the logs and found nothing" |
| It builds / the tests pass | The log line showing the step ran | A green job that may have skipped |
| This command has an effect | Before/after around the command run alone, from a differing start state | The value was right afterwards |
| The setting was reverted | The consumer observably acting on the new value | The write succeeded |
| A mutation proved the test's power | The injection asserted at the intended site, neighbours unchanged | The mutated run came back red or green |
| Nothing has arrived yet | The same query returning a known existing event | An empty poll |
| A scripted document edit is correct | Whole-file invariant counts unchanged + a render/re-parse | The new text is present |
| A generated command sequence works | It ran in an authorized isolated test environment, both arms | Its text fragments parsed test input |
| The watched jobs all passed | Per-item states: each passed, or skipped for a confirmed reason | The watch command exited 0 |
| A guard catches a class of regression | The classes tried, red/runs for each, untried classes named | One mutation went red |
| A control run exercised the old code | The root the control harness resolved, inside the control directory | The control run passed |
| A figure shows X | A rendered view of that page | The extracted text order |
| A generated document's identifiers are right | Each checked against an existence oracle | Links resolve and copies agree |
| A setting stays applied | Other writers enumerated, plus a delayed re-check or a drift guard | A read-back right after the write |
| A comparison rule identifies the same document | Two matching pairs pass and two near-miss crossed pairs fail | Every line of one appears in the other |
| Two runs differ only by my change | A diff of their label sets, each difference attributed | The PASS count moved by the expected amount |
| A is synced to B | A content comparison over the sync scope, with the exclusions listed | The remote ref or sync marker exists (it shows only that a push ran) |
| A branch is absent from a clone | The remote-tracking refs as well as the local branches | The local branch listing |

### Adds to Common Failures

- Treating "blocked" / "not found" / "no output" as proof without a positive control
- Citing a CI job as evidence without checking whether its steps executed
- Reading a mutation result before asserting the mutation was actually injected — and injected at the intended site
- Writing a verification claim into a commit message, comment or document in the same step that produces the evidence
- Publishing a figure while the check that verifies it is still running
- Filling a timestamp or a `since` baseline from an estimate of elapsed time
- Treating "the test passed on the first run" as "already implemented" without measuring the precondition
- Trusting a wait/watch command's exit status instead of the per-item states it printed
- Writing that a guard "catches" a class you never mutated, or merging probabilistic and structural detection
- Building a control directory from symlinks for a harness that resolves its own path
- Re-running a mutation in a shared copy without re-applying it in the same command
- Reporting a runtime setting as applied from one read-back taken right after the write

### Adds to Rationalizations

| Excuse | Reality |
|---|---|
| "The attack was rejected, so we're safe" | Show the same probe landing first |
| "The parser accepted it" | Which parser? Lenient ones pass defects |
| "CI is green, so it builds" | Green can mean the build step was skipped. Read what ran. |
| "I reverted it and the gate stayed green, so this change isn't covered" | Check the mutation landed at all, and landed on the right line |
| "I ran it and the value is correct" | From what starting state? A no-op looks identical |
| "The monitor has been quiet, so nothing has come in" | Prove the monitor can still match. Silence is also how it breaks |
| "The replacement worked — the new text is there" | Count what should NOT have changed |
| "It's roughly 19:58 now" | Read the clock. An estimated baseline fails silently, forever |
| "The watch exited 0, so CI passed" | Read the per-item table. The exit status may cover only the gating subset |
| "The translation diff shows three changes" | Diff the originals. A derived copy can omit a change made in the source |
| "That mutant survived, so the test is weak" | First prove the mutated line runs under that test |
| "I read it back and it's set" | That was one instant. Who else writes that knob, and what does it read later? |
| "Every line of the document is on the page" | Containment passes a version that only adds text. Cross-check with a near miss |
