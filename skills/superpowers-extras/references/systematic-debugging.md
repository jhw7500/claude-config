## superpowers:systematic-debugging

### Adds a precondition to Phase 1

**Read the failing thing's own output before you name a cause.** Open what the
failing component itself produced: CI job logs, stderr, exit status, the
response body, the destination that was written to. Then quote the line that
supports your diagnosis. If you cannot quote one, what you have is a hypothesis
— say the word "hypothesis" when you report it. Reaching for a plausible cause
before reading available output inverts the cost of investigation: the read
takes seconds, and the guess buys a wasted cycle plus a claim you have to
retract.

### Adds to evidence gathering

- A success exit code is not proof the work happened — check the destination for
  the record the work claims to have created.
- Check that the TOOL produced the output, not your shell: an empty or
  oddly-shaped result is often your own quoting or redirection having eaten the
  query.
- Before re-running a failed job or command, establish that the failure is
  non-deterministic. "Flaky" and "sporadic infra failure" are diagnoses and need
  the same evidence as any other — retrying a deterministic failure is
  structurally guaranteed to reproduce it and costs a full cycle.
- Do not confirm a cause by running the suspected operation and then reading the
  expected value. That is compatible with the operation being a no-op that
  returns success while some other path set the field. Establish a differing
  start state, run the operation alone, compare — see "Post-state is not
  evidence of causation" under verification-before-completion. A diagnosis built
  on an uncontrolled confirmation reads as solid, gets written into a fix, and
  is only contradicted much later.
- Before discarding evidence as a tooling error ("that reading can't be right,
  the parser must be off"), measure it again with a second, independent method.
  Until that re-measurement contradicts it, keep it as a live hypothesis, not
  noise: surprising evidence is more often a lead than a bug in the probe.
- When reproducing why a gate or controller blocked something, run its exact
  recipe — the argv and environment the controller itself builds, read from its
  source — not a similar-looking command. A near-copy can land on the right
  cause by luck and still mislead the re-check after a fix, because it exercises
  a different mechanism. A harness that calls the controller's functions
  directly should start by reading and meeting their preconditions, not by
  discovering them one rejection at a time.
- **Keep your own tooling out of the evidence.** Inspect artifact and evidence
  directories with absolute paths from a neutral working directory; never `cd`
  into them. Harness hooks keyed to the working directory can create their own
  state inside the tree you are observing — tripping the subject's permission
  checks and contaminating preserved failure evidence. Before attributing a new
  failure to the system under investigation, list the files in the observed tree
  that are newer than the start of your investigation.
- **A remembered failure must carry its cause condition.** Before re-citing a
  past failure ("this produces an invalid-format error"), check that the cause
  condition of that case holds now; the same symptom from a different cause
  predicts nothing here. When a cheap direct trial exists within the authority
  you already have (load it once, run it once), run it before asserting the
  failure; a trial on shared or target hardware still needs its usual approval.
- **When a recorded measurement and a code reading disagree, ask whether they
  saw the same layer.** Production, transport and display are different layers:
  a value set correctly inside the program can still be dropped by a log
  daemon's own filter. An absence observation ("it did not show up") can be
  created at any layer, so it is evidence about none of them until the layer is
  identified. Reject neither side before that.
- **A resource and the marker that announces it are different states.** When a
  consumer "cannot use X", check X itself and, separately, the marker the
  consumer actually reads (a flag file, a ready file) — follow the consumer's
  condition down to the check. Enumerate every writer and every deleter of the
  marker; when there are more deleters than writers, the asymmetry is the defect
  site. A recovery path that bypasses the managing service and repeats only the
  real action typically leaves the marker missing. Correlate the marker's last
  change with deploy and upgrade history.
- **Stopping a process does not reset the device behind it.** A driver can keep
  state across a userspace restart (a generation, epoch or configuration
  fingerprint) and refuse a different configuration within the same epoch. Read
  the state the driver exposes before and after a restart instead of assuming
  re-initialisation, and find out from the driver code what advances it.
  Read-only evidence comes first: this rule grants no authority to reset,
  unbind or power-cycle anything.
- **A stable error code is the address of the rule.** When a tool, hook or CI
  rejects you with a constant-looking code, search the decider's source for that
  code before your second attempt — the matching branch states the accepted
  form. Two consecutive attempts that return contradicting codes mean your model
  of the rule is wrong: stop guessing. A large source is no reason to skip the
  search; only the branch that uses the code needs reading.
- **Validate a positional parse against a value you already know.** Flat or
  positional tool output (`atop -P`, `sar`, `/proc` files, a CSV without a
  header) parsed with an off-by-one column offset still yields well-formed
  numbers, and nothing in the pipeline fails. Before using any number, check
  one parsed field against a known invariant — CPU tick fields summing to
  interval × HZ × CPU count, physical memory equal to the host's RAM, page size
  equal to the platform's. An implausible value is a column-offset signal, not
  a finding.
- **An average excludes only causes slower than its window.** Before writing
  "X was not involved" from telemetry, put the telemetry's sampling interval
  next to the claim and compare it with the timescale of the suspected
  mechanism. If the mechanism is faster than the sample, the claim is limited
  to "no sustained X": take one short high-rate sample, or read counters that
  integrate every episode (throttle and power-limit event counts, error
  counters), before excluding it.
- **A fallback message at the end of a command chain names the last branch,
  not the cause.** A check that chains a file lookup and a probe tool with
  `&&` and prints "no file" for any failure in the chain reports a missing
  probe binary as a missing file. Before running a plan on a new target, check
  that every tool the plan's commands call exists there; when a chained check
  reports a generic failure, run each link of the chain by hand on the target
  and record which link fails.

### Adds to Phase 1 — evidence in multi-component systems

**Look for one ancestor before you branch into two bugs.** When several symptoms
are reported together, the presence of a plausible local explanation for one of
them (log rotation, a restart, a config drift) is exactly what stops the
investigation early. Ask first whether a single cause produces all of them.

- **"Running" is not innocence.** Classify each component as producer or
  consumer of the data in question. A consumer that is healthy but idle is
  evidence about its *upstream*: an empty output with a running writer means the
  writer received nothing, so look at who was supposed to generate the events.
- **Read the unit's conditions, not just its body.** For service managers, a
  unit skipped because a condition was unmet may not appear in failure-only
  log searches. Inspect status output, condition results, drop-ins, and the
  relevant journal instead of relying only on error-level messages. Read those explicitly before concluding a service
  "just isn't doing anything".
- **An experiment's gate outlives the experiment's flag.** A drop-in or
  override installed on a persistent path but keyed to state on a volatile one
  (a flag file under a `tmpfs`) becomes permanently fail-closed at the next
  reboot: the flag evaporates, the gate does not. Teardown for a temporary gate
  means removing the gate itself, not just the state it reads.
- **An error's wording does not say which layer produced it.** When a client
  wraps a remote service, reproduce once through the client and once with a
  direct minimal request to the service, and compare any suggestion or
  enumeration in the error ("did you mean …") with the client's own local
  catalog. Only a failure that also reproduces on the direct call is a
  server-side fact. Check account, quota or plan state on that same call: a
  client-side fix can be necessary and still not sufficient. Isolating a CLI's
  configuration for this can need an isolated home directory, not only an
  alternate config directory — legacy dot-directories still load.
- **Inherited state starts at a boundary, not where it is held.** For a
  variable inherited down a process tree, list every holder
  (`/proc/*/environ`), keep those whose parent lacks it — an unreadable parent
  environ is "unknown", not a boundary — and group them by start time and
  top-most holding ancestor before scanning configuration files.

**No window into internal state? Use the subject's own diagnostic paths.** When
the usual inspection points are unavailable (no kernel stack, memory or register
access), look in the subject's source for an existing path that reports the
state you need — a warning that prints a stored owner, a value carried in an
error return — and use it as a non-destructive probe. Run a positive control
first: confirm the probe reads a known live state before you trust what it says
about the faulty one.

### Adds to "Phase 3: Hypothesis and Testing"

**Reproduction is not attribution.** For a failure that needs two preconditions
at once, widening both and watching it fail does not say which one causes it,
and widening only one and seeing no failure does not refute it. Run a
reproducing arm (fails) beside a discriminating arm that differs from it in
exactly one factor (passes); only that pair attributes the failure to the
factor. Combinations you did not run stay unverified.

**Once a mechanism hypothesis exists, build its trigger.** Construct the
condition the hypothesis requires and test it deterministically instead of
waiting on a probabilistic reproduction (a kill loop that hits one time in
ten). A deterministic trigger is cheaper, and its negative result means
something. This is the debugging side of the rule in
[test-driven-development.md](test-driven-development.md) that probabilistic
preconditions must be forced, not hoped for.

**An isolated copy is trusted only after it reproduces the base.** A failure in
a fresh sandbox, view or worktree is evidence about the change only if the same
check passes there on the unchanged base. If the base fails there too, it is an
environment defect, not a finding about the change. Before blaming the copy's
location, test load and concurrency — run the check alone, then under CPU load
and beside a concurrent run — because a suite that passes when idle can fail
under load alone or when two runs overlap.

### Adds to Red Flags

- "CI is flaky, just re-run it" (said without having opened the log)
- "It returned success, so the work happened"
- "Two things broke at once, so there are two bugs"
- "That service is running, so it isn't the problem"
- "I ran the command and the value is what I wanted, so the command works"
- "That reading can't be right — it must be a parsing error"
- "It failed once I widened everything, so I know the cause"
- "The ready flag is missing, so the resource is broken"
- "The averages were normal, so load isn't involved"
- "The error says the model is unsupported, so the provider dropped it"

### Adds to Rationalizations

| Excuse | Reality |
|---|---|
| "CI is flaky, re-run it" | Open the log first. A deterministic cause makes the re-run a guaranteed repeat. |
| "The command exited 0, so it worked" | Exit code reports the command, not the effect. Check the destination. |
| "The log is empty because of rotation" | A plausible local story for one symptom is what stops you finding the shared cause. |
| "The unit is active, so it ran" | Conditions skip units silently, and skips are not failures. Read the drop-in and condition lines. |
| "Restarting the service reset the hardware" | Read the state the driver exposes, before and after. Process and device lifecycles differ. |
| "The code says the setting applies, so the measurement must be wrong" | Ask which layer each one observed before rejecting either. |
