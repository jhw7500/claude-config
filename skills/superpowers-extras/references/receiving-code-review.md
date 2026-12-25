## superpowers:receiving-code-review

### Adds to evaluating a suggestion

**Before rejecting a demand as impossible, ask which layer it is impossible
at.** "The test doesn't verify real state change — a regression where the
command silently does nothing would pass" is a legitimate observation even when
the test is a unit test with stubbed externals, where observing real state
change genuinely cannot be done. Impossibility is a property of the *layer*, not
of the requirement. Walk it up: unit → integration → real environment, and find
the layer where the property is measurable.

Rejecting an out-of-layer demand at its original layer leaves the gap the
reviewer identified fully intact, while producing a technically-correct reply
that closes the thread. Running the same block verbatim in a real environment
and measuring before/after usually costs little and frequently returns more than
was asked for — idempotency, ordering and permission behaviour fall out of the
same run.

When you do relocate the check, say so in your reply, and record why the
original layer cannot host it — otherwise the same finding is filed again on the
next review.

**Widening an exclusion weakens a protection.** When a suggestion widens what a
guard, filter or validator lets through — a broader boundary, an extra skip
pattern — enumerate the inputs the wider exclusion newly admits, not only the
false positives it fixes, and run those inputs against the base and the
candidate. Prefer the formulation that mirrors the source of truth's own rule
over a broader lexical one. A regression suite and a real-data replay measure
accepted-good inputs; neither contains adversarial inputs at the new boundary,
so "no diff on the suite" says nothing about what the change now lets through.

**When fixing a demonstrated bypass, test the fix's shape before its content.**
If the fix is a list of things to strip, escape or normalize, first try to name
three members of the class that the list does not cover — another escape
family, overstrike, a zero-width format character. If you can, the class is
open-ended: refuse on the presence of the whole class instead of normalizing
its known members. This is the global rule "생성·수정 전 주변 열거" item 4
(remove rather than defend) applied at the first fix rather than the third.
Inside subagent-driven-development it applies to blocking findings only (see
"Adds to the implementer brief" there); a bypass of a security guard is a
security finding.

**A reviewer's factual claim is a hypothesis; measure it before acting on it.**
Sort findings into design or readability opinions and claims about behaviour or
quantity — "this input raises", "this blocks for hundreds of milliseconds", "the
document says X in three places". A behavioural claim is usually settled by a
seconds-long experiment: call the code with the input the reviewer names, time
it at the upper bound. Record the measurement and the reproduction command with
the decision, so the same finding is settled at once if it returns, and pin a
disproved claim with a regression test that catches a later change that really
breaks it. Before a reviewer's count or citation enters a durable artifact,
recount it and open each cited line: the problem a finding points at is usually
real, while the supporting detail — the count, the line it cites — is where it
goes wrong. Dense `file:line` evidence is a signal of accuracy, not a
guarantee; the sentence you copy into the artifact stays your responsibility.
This also holds for a finding you leave unfixed and pass on: its impact
sentence ("fix before first use") sets your human partner's priority. Run the
cheapest check of that impact first, or write "reviewer's claim, not checked
by me" beside it.

**A predictor of a later step's refusals is an invariant you cannot
enumerate.** When a read-only check is meant to predict every refusal of a
later side-effecting step (a plan phase mirroring a deploy or wiring phase)
and a review finds a second counterexample of the same class — a permission,
a leftover transaction, a symlinked root — stop patching the predictor.
Reorder instead: run the side-effecting step before the irreversible one, with
a rollback from recorded preimages whose coverage you can enumerate (your own
write sites). Keep the predictor only as a best-effort early warning.
