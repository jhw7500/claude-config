## superpowers:requesting-code-review

### Adds to How to Request — a reviewer that runs bypass candidates

When a reviewer or critic must confirm by execution that a gate, scanner or
blocker misses a candidate input, telling it to use a harmless payload is not a
control. Twice a probing agent ran the real `gh pr create`: once from a heredoc
inside a script file, which the hook guarding the session cannot see, and once
after a hook refused the command that would have created its fake `gh`, so the
real one ran. Each time only a missing repository or missing arguments kept a
PR from being created. Put three things in such a prompt:

- Never execute the dangerous command itself. Prove the mechanism with a
  harmless stand-in such as `echo` or `printf`, and keep probes that name the
  dangerous command to static scanning.
- Run every execution with a prepared shim directory first on `PATH`, holding
  a fake for each dangerous program (`gh`, `curl`, a `git` that refuses
  `push`), in an empty working directory outside any repository. A shim catches
  only a bare name looked up on `PATH`. Never execute a candidate that names
  the program by path, changes `PATH`, or reaches it through a function or an
  alias: judge it by static scanning, or run it only where the real tool, its
  credentials or the network is missing.
- Before running anything that relies on a stub, assert in that same shell that
  the stub is what the name runs: `type -t <name>` prints `file` and
  `type -P <name>` prints the shim's path. `type -P` alone also prints it when a
  function or an alias of that name would run instead. A setup step that a hook
  refused leaves the real tool in place.

### Adds to How to Request — enumerate the prose's mechanism claims

Reviewers verify what they are asked to verify. When a diff adds documentation
or guidance prose, pull out each mechanism claim it makes — how a file is
deployed (link or copy), the order steps run in, what an external tool or a
gate does or rejects — and list each one in the reviewer prompt as an item to
confirm or refute against the code or by running it. An enumerated claim gets
checked against its primary source; an unenumerated one passes on how
plausible the sentence sounds, and a code-focused review then approves a
factual error.

- When a rule transcribes a contract's exception forms (sentinels, escapes,
  allowed values), take the whole set from the spec's table or the validator's
  constants, not from an example — and enumerate that claim too.
- A safety-net sentence ("re-validate afterwards") is itself a claim to
  enumerate: it hides any violation its validator cannot catch.
- When the same policy text is copied into two consumers, ask for an
  equivalence assertion with host-specific tokens neutralised, plus a mutation
  experiment showing the assertion fails when one copy drifts.

### Adds to reading the response

**Read the counters, not the summary sentence.** Automated reviewers frequently
publish a human-readable verdict ("No findings", "No validated blocking issues")
alongside machine counters from their own internal filtering — for example
`accepted=0; filtered=1; filtered_max=MEDIUM` a line above. A non-zero
`filtered` / `suppressed` / `skipped` / `dropped` counter means findings *were*
produced and something else discarded them; that judgement is the bot's quality
heuristic, not a review outcome, and the discarded finding can be entirely
valid. Recover the originals from the run log or artifacts and judge them
yourself.

A non-zero counter requires inspection, not an automatic blocking verdict.
Verified duplicates or justified exclusions can coexist with a CLEAN result.
Apply the repository's actual review gate after examining the discarded payload;
if the payload is unavailable, report the unresolved evidence gap rather than
inventing either approval or a finding.

**Enumerate the channels a reviewer can answer on before concluding it has not
answered.** A reviewer that fails — quota exhausted, environment rejected,
connector error — often reports that failure on a *different* channel from the
one carrying its reviews: a plain comment on the request rather than a formal
review or an inline note. If your polling only samples the formal channel, a
verdict available in seconds is indistinguishable from silence and you wait out
the entire timeout, then misreport the cause as a timeout rather than a refusal.
List the channels first (formal reviews, inline comments, plain comments,
reactions, status checks), sample the applicable channels, and classify a
failure body only after verifying the actor and its association with the current
request/head. An old failure or another author's comment is not a current verdict.

**Report settled blockers promptly; preserve required completion gates.** If a
terminal failure already prevents progress, report it now and identify the
outstanding responses. Do not infer approval from silence or advance a merge
while required reviewers or checks remain incomplete. Follow the repository's
explicit waiting, retry, and terminal-state policy.

**Turn a confirmed tooling gap into a scoped next action.** If the user asked
for implementation and the gap is within that scope, reproduce it, fix it, and
add a regression test. For a read-only investigation, preserve the evidence and
propose the fix; do not change tools, create issues, or expand the task without
the required authority.
