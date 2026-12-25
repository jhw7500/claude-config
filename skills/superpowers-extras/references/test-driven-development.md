## superpowers:test-driven-development

### Adds to Verify RED

**Read both arms.** A red/green pair is a two-sided instrument, not a
one-sided gate. When you run a control arm (feature present) beside a mutation
arm (feature removed or reverted), an unexpected result in EITHER arm is a
finding:

- **Mutation arm green for a claimed change detector** → this indicts your
  harness, not the subject. The test cannot detect the change it claims to test.
- **Control arm red while the mutation arm behaves as expected** → this is
  evidence about your harness or your usage of the API before it is evidence
  about the subject. Diagnose the harness before you conclude "this can't be
  done" and abandon the approach — an unexpected control failure has wrongly
  killed workable designs.

Reading only the arm you expected to pass discards half the instrument's
diagnostic value.

**Name the test's claim before interpreting its arms.** A change detector
must distinguish old from new behavior. A preservation guard checks an
invariant that should hold in both; keep useful guards and report their count
separately, not as evidence that the new behavior was detected. A suite with
only preservation guards has not yet demonstrated the change.
If the old code cannot host the new tests because the same change added the
injection point they use, build the control from the old behavior plus only
that injection point, so the arms differ in behavior alone.

**Probing a third-party extension point?** Exercise every declared variant of
it — the argument-taking form and the no-argument form, each registration shape
the API documents. Per-variant dispatch contracts are where undocumented arity
and signature traps live: one variant works while another drops the connection
or throws from inside the library. A probe that tries a single variant reports
the library's capability wrongly, in either direction.

**A test that passes on its first run has two possible meanings** — the
implementation is already correct, or the harness never established the
condition the test needs. You cannot tell them apart without measuring the
precondition. So before you conclude "already implemented", assert that the
setup actually holds: the file is in the state the test assumes, the process is
in the namespace, the resource is absent. Probabilistic preconditions (a PID
being free, a port being unbound, a cache being cold) must be *forced*, not
hoped for — a build host with hundreds of processes will accidentally satisfy a
condition that the real target, with a handful, never does. Where the condition
cannot be forced in this environment, exit with a distinct **skip** status; do
not let it report as a pass.

**A "0 failures" from a concurrency stress run needs the overlap count on the
same line.** A harness that starts instances in the background and waits
records nothing about whether their execution windows met, so a clean result is
what a run that happened to serialize would also give. Record each instance's
start and end time, count the rounds whose windows overlapped, and report "0
failures in N rounds, M overlapped". That the unfixed code failed under the
harness shows the harness can overlap; it does not show that each later round
did.

**Choose the mutation at the contract boundary the assertion names.** When a
characterization test cannot be made red by reverting (there is no production
change to revert), mutate the function whose return value the test actually
observes — not one internal guard on the way there. Redundant defenses make a
shallow mutation a false negative in both directions: the assertion stays green,
and you conclude either "the test is vacuous" (wrong) or "verified" (worse). If
a contract-level mutation stays green, look for a second independent guard
before declaring the test worthless.

**A control built from symlinks is not isolated.** When the new test must run
against the old code in a separate control directory (so that the shared
worktree is never reverted), a control whose subtrees are symlinks back to the
real tree defeats itself as soon as the harness locates its subject through a
canonicalised path (`resolve()`, `realpath`, `readlink -f` on its own file):
the control computes the real root, exercises the new code, and its pass reads
as "the old code already satisfied the test". Make the control a physical copy
of every path the test uses to find its subject. Before trusting a control run,
print the root the harness actually resolved and assert it lies inside the
control directory.

**A control run of the old code can itself be the interference.** When the
defect being reproduced is interference through a resource the host shares (a
fixed path, a port, a name), running the unfixed code disturbs every other user
of that resource. Isolate the resource before the first run of the old code: a
private `/tmp` namespace, a container, a dedicated host. A check that nothing
else was running at the start does not stop another run that begins during
yours.

**Replacing an interpreter of input? Compare values, not verdicts.** When a
parser, serializer or format converter is replaced, run the old and the new
implementation over the same fixtures and compare their outputs. Both can
return success while producing different values — the old one may quietly
return a neighbouring section's value — so a pass/fail oracle hides exactly the
defect that matters. Keep the old implementation reachable by the test (a build
of the previous revision, or a pinned test-side copy) until the comparison is
done; whether it also stays in the production build is a separate decision.

**For an intermittent defect, run the revert arm first and judge by rate.**
Forcing the failing code path to run (a lowered threshold, a loop) does not by
itself recreate the condition under which the defect appeared. Use what the log
of an observed failure recorded about that moment as a candidate acceptance
criterion for the reproduction, not as an established cause. Run the original
code under your condition before the fix: zero failures in the fixed arm is
evidence only when the original arm fails at a measurably non-zero rate under
the same condition, and the number of runs makes that zero unlikely by chance.
A clean original arm means the condition has not been shown to test the fix;
it does not by itself identify which state the defect needs.

### Adds to GREEN — minimal code

**A new rule built on an existing helper inherits that helper's bias.** When a
new detection or refusal rule calls an existing helper as its predicate, first
say whether the helper is precise or deliberately conservative: a fallback
built to over-approximate when the full parser fails is the second kind. For a
conservative helper, replay real inputs (a corpus, a command history) through
the old and the new code before committing, and count the verdicts that
changed. Every targeted test passed for one such rule, while a replay of 61k
real commands showed 300 harmless commands newly refused; switching to the
full parser's judgement still left 200, and only anchoring the rule to the
design note's own wording ("refuse only when a candidate exists") brought it
to 5. When a new flag keys on an existing condition variable, list what that
condition already covers first: one broad `unresolved` condition also covered
reserved words.

**Editing a conditional chain is a structural change, not a text change.**
After splicing a new branch into an `if / else if / else` chain, diff the *set
of conditions* before and after: every original predicate must still be present,
in the same order. A search-and-replace that rewrites a chain element can
replace a guard instead of preceding it — an auth or validation check
disappears, the suite stays green, and the new tests pin only the new behaviour.
New tests prove the new behaviour; only a pre-existing negative test proves you
did not remove an old guard. Before writing code into a guarded path, locate the
test that pins the guard — and if there is none, write it first, so its
accidental removal turns red.

### Adds to test construction

**Do not build a substring assertion out of values that can contain each
other.** When a test redirects a hard-coded production path to a temporary one
and then asserts `original_path not in result`, giving the temporary path the
same directory shape as the real one (`{tmp}/etc/ssh/...`) makes the result
*contain the original as a suffix* — the assertion fails while the substitution
was perfectly correct. Choose deliberately dissimilar names for redirected
targets, and leave a comment saying why: "make it look like the real path" is an
easy and plausible-sounding regression. More generally, before asserting
anything by containment, establish that the compared values are not prefixes or
suffixes of one another.

**Split an invariant's tests by the argument's three states.** For a rule such
as "this optional add-on never disturbs the main operation", test the argument
(1) absent, (2) present and valid, and (3) present but invalid — empty string,
wrong type, out of range. Invariants break most often in the third state, and
the absent case never reaches it. Check separately whether a layer that runs
*before* the main code (an argument parser's type conversion, schema
validation, a decorator) rejects the invalid value first: that layer turns a
fail-open add-on into one that stops the main operation. If a contract says to
always pass the argument while another passage says the value can be missing,
that combination is a third-state test case.

**An ordering assertion needs a fixture in which the candidate orders
disagree.** When a test asserts an order by key K with tie-break T, build the
fixture so that K order, T order and input order each give a different
sequence, and include at least two items with equal K whose T order differs
from their input order: without such a tie, dropping or reversing the tie-break
changes nothing. A fixture whose most frequent item was also first by value
kept a "sorted by count, ties by value" test green under a mutant that sorted
by value alone; listing the mutants before running them found it, and moving
the most frequent item last by value killed that mutant.

**A fake carries only your belief about the real tool.** Code that depends on
the output shape of an external tool (a container engine's rendered config, a
CLI's JSON, a parser's tree) can pass every fake-based test and still fail on
the first real input, because the fake reproduces what the implementer believes
the tool prints. Capture the real output once through a call that changes
nothing (render, parse, config dump, help text, dry run), pin it as a fixture,
and record the capture command and tool version beside it. Check a reviewer's
proposed flag or fix against the same capture before adopting it.

**When a fixture moves to a per-run temporary directory, delete it only on
pass.** Removing it unconditionally at exit (an `atexit` hook, a `trap`) also
removes the logs and captured output of a failing run, which the old fixed
location kept for diagnosis; isolating a test must not reduce what a failure
leaves behind. Clean up at the end of the passing path and leave the directory
in place on failure. In a design note's failure-mode check, ask where the
diagnostics of a failed run are kept.

**A hard-coded input location is a verification barrier you can remove.** When
the code under test reads a file at a fixed absolute path you cannot write (a
system configuration directory), do not settle for "reading the code, it looks
right". Make the location injectable with the smallest change — a build-time
override such as `#ifndef` around the constant, or a parameter — as part of
the verification work, then run the real code path against several fixtures.
It is a legitimate production improvement; say so in review.
