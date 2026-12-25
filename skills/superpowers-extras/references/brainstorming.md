## superpowers:brainstorming

### ⚠ Amends an existing rule — "The Conversation"

The plugin copy says:

> Ask one at a time.

**Read it as this instead**, once you know why they want it. Until then the
plugin's "Get them describing" stands: one open question, no example answers.

- **Dependent questions go one per message.** If a later question's framing or
  option set would change depending on an earlier answer, it MUST wait for that
  answer. This is what the rule protects: never ask a question whose premise is
  not yet established, and never stack such a chain into a single message.
- **Independent axes may share one message** when the harness offers a
  structured multi-question prompt. The test is mechanical: can you write out
  each axis's full option set without knowing any other axis's answer? If yes
  they are independent, and serialising them costs your human partner round
  trips for no comprehension benefit. If you cannot tell, split — the rule is a
  dependency constraint, not a licence to batch.

### Adds to "How it gets made"

- **"Shared X" names a goal, not a mechanism.** Before you propose any way to
  share, sync or replicate state between machines, projects or people, settle
  two framing questions first, one per message as plain questions: cadence and
  unit. (The ranges — continuous, scheduled or only on request; everything, per
  project or per item — are for your own framing, not a menu to show.) The
  mechanism — a mount, a sync daemon, a script run by hand — usually follows
  from those two answers.
  Designing the mechanism first anchors the conversation on its failure modes,
  and the correction then arrives after the design is already written.

### Adds to "Do recon"

- **A risk about an input that already exists is a lookup, not a mitigation.**
  When a design says "we could not obtain the real file, config or sample, so a
  strict parser might reject it" and proposes a fallback, first check whether
  the real artifact can be read now through access you already have, and if it
  can, read it. A mitigation designed around a fact you
  could have looked up only makes the failure safe; it does not make the change
  work. Stay inside existing access — this does not
  authorise new credentials or wider reads.
- **For an environment split or replication, recon has a data-flow axis.**
  Beside assets, services and secrets, list for each scheduled job and daemon
  what it reads (paths, hosts, databases) and whether any of those inputs would
  now be produced on the other machine. Also look for existing multi-host hooks
  (remote host lists, ssh or rsync to named hosts): they reveal earlier attempts
  and dead configuration. Consumers of data that will now be produced elsewhere
  are what silently breaks after a split, and size or ownership listings do not
  show them.

### Adds to "Lay out the approaches"

- **Cost an integration point by what it can reach, not by where it sits.**
  Before quoting the size of any approach that hooks into existing code ("just
  patch line N", "a one-line change here"), state the execution context at that
  line: privileges held, working namespace (chroot/jail/container), sandbox or
  seccomp state, and whether the resources the hook actually needs are reachable
  from there. Locating where to insert code is not the same as establishing what
  that code will be able to do. A size quoted before that check can be off by an
  order of magnitude — and every trade-off you weighed against it silently
  inherits the error.
- **Read the procedure before offering ways to run it.** When the options of a
  question are different ways of running a documented procedure, read that
  procedure's section end to end before writing the options, and quote in the
  question itself any sentence that forbids or prescribes one of them. A
  keyword search finds where a topic is discussed, not what is prohibited
  there: rules are often phrased without the keyword you searched for. After a
  first miss of this kind, read the whole governing section before any further
  claim about that procedure, not only before recommendations.
- **Replacing a tool means matching what it actually does, not what its config
  says.** When an approach replaces or re-implements an existing tool, cost it
  against the tool's effective behaviour at the version actually in use —
  inherited presets, default ignore lists, implicit grammar — not against the
  local config file, which shows only the overrides. If the effective set is
  not already readable in the project, look it up (the tool's published
  source or package) as recon. Without it, say the
  equivalence is unverified. An approach costed from the visible config
  silently narrows behaviour and is called "small" for the wrong reason.
- **Cost removing an exemption by removing it once.** An exemption or a loose
  admission rule accumulates dependents that production code does not show:
  test fixtures and harness scripts written while it existed assume it, so a
  search of production paths undercounts the scope. Search the whole
  repository for the condition, not only the package directory. The honest
  estimate is to apply the one-line change to a throwaway copy, run the full
  suite once, and count the failures and distinct call sites — that runs code,
  so offer it as a spike; your human partner decides. Without it, quote the
  scope as unmeasured.

### Adds to Red Flags

| Thought | Reality |
|---------|---------|
| "I found the exact line — it's a one-line patch" | A location is not a cost. Check the privileges, namespace and sandbox state at that line before quoting a size. |
| "These questions are related, so I'll ask them one at a time" | Related ≠ dependent. Serialise only when one answer changes another's option set. |
