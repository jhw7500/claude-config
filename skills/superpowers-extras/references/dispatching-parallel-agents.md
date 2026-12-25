## superpowers:dispatching-parallel-agents

These additions apply to any delegated agent, including a single one dispatched
outside this skill.

### Adds to "Agent Prompt Structure"

- **Ask an investigation agent to split its confidence.** Require the report in
  two parts: CONFIRMED (each fact with file:line evidence) and UNCERTAIN (each
  with the means that would verify it). The uncertain list becomes the next
  experiment plan instead of being buried in prose.
- **When the delegate must enumerate a defect class, give two vocabularies.**
  List the vocabulary of the behaviour that changes, and separately the
  vocabulary of what the change makes unreachable: the names, arguments and
  comment wording of code paths that stop being exercised. A change that
  removes a behaviour makes every sentence describing it false, and a delegate
  that searches only the new behaviour's terms leaves those sentences behind.
  Tell it to report a behaviour change outside the brief as a proposal, not to
  make it; if it makes one anyway, it reports whether every path of that
  behaviour got the same change.
- **For inventories of configuration, allow-list what may be printed.**
  Secrets appear in at least three shapes — environment values,
  `--flag=value`, and `--flag value` — and a redaction that enumerates shapes
  misses one. When an agent inventories configuration or processes that may
  embed secrets, tell it to print only structure (server names, command
  basenames, environment key names, flag names, argument counts), to treat whole
  argument arrays as sensitive, and to scan its planned output for key-like
  strings before returning. Prefer an existing redaction helper over a pattern
  the agent writes on the spot. Truncating output limits volume, not
  sensitivity; a secret found in a process argument list is itself a finding to
  fix.
- **Pass each premise with its confidence grade.** A premise written into a
  prompt becomes, for the agent, a confirmed fact. Mark as confirmed only what
  you saw in tool output in this session; mark the rest "estimate — verify or
  refute", and ask for refutation explicitly. Work out any number the premise
  rests on (a macro expansion, a type size, an ABI value) before you send it.
- **Grade a shared brief line by line.** A confidence label on a section is
  inherited by every line under it. In a brief shared by several agents, give
  the grade per line — the command that showed it, or "estimate, verify or
  refute" — not per section, and make a pre-dispatch pass: for each line under
  a "confirmed" heading, name the tool call that produced it or move it to the
  estimate list.
- **Keep a read-only agent's writes out of the repository.** Say that the
  repository is read-only for it and that anything it writes goes to absolute
  paths under a scratch directory — a `cd` may not stick, since some harnesses
  reset an agent's working directory between commands or refuse to leave the
  project root. Make "the repository's working-tree status is unchanged from
  when you started" an end condition it reports. After each delegated run,
  check the repository's status yourself: a mistyped redirection writes into
  whatever the working directory is, and agents rarely report the stray file.

### Adds to "Review and Integrate"

- **Delivery of a result is not termination of its producer.** A completion
  notice can carry a complete, well-formed result while the agent is still
  running, and its later final answer can differ materially. Before consuming an
  agent's output into anything expensive to reverse — sealing, publishing,
  committing — confirm the agent is terminal through a channel other than the
  one that delivered the output, such as a liveness listing. When the two
  disagree, keep waiting within your wait budget; if the budget runs out,
  report the agent as still running rather than consuming its interim output.
- **Spot-check evidence the agent claims to have computed.** Scan claimed
  digests for repeating or patterned hex, and recompute at least one digest over
  output you can reproduce yourself. A claimed empty-input digest proves only
  that the output was empty — it is a widely memorised constant, so confirm the
  output really was empty and never count it alone as authenticity evidence. A
  confidently formatted result can still be fabricated.
- **Read a report's tool failures first.** If the agent says its primary tool
  failed, treat anything in the report not marked as coming from a working tool
  as fallback-channel material, not as the primary channel's result, and ask for
  such a failure to be stated at the top of the report.
- **A status marker an agent relays is the record's state at its last update.**
  When a report says "not sent", "pending" or "not done" because a document
  says so, relay it as "per the record". Before planning an outbound or
  irreversible action from it — sending mail, publishing, filing — confirm the
  current plan with your human partner; the work may already be done through
  another channel.
- **Check a delegated conclusion's classification step, not only its quoted
  lines.** A name is a claim about function made by whoever chose it: a line
  that a decompiled device tree and a driver both call "reset" can be a power
  rail, and only a commented source-level description says so. When a
  conclusion depends on what a named signal physically does, look for the
  hardware description at source level (a commented device tree, schematic
  notes, commit messages) before classifying by name, and list those sources
  in the brief. Search the document being edited for existing statements about
  the same pins or components first.
