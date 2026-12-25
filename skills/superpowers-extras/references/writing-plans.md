## superpowers:writing-plans

### Adds to "Global Constraints"

- When the plan replaces or re-implements an existing tool, add one line
  naming the tool, its pinned version and where its effective rules were read
  (inherited presets and default ignore lists included). Put the exact rules
  and test vectors in the owning task as a test step, so the copied rules are
  checked against them (see "Replacing a tool means matching what it actually
  does" in [brainstorming.md](brainstorming.md)).

### Adds to Self-Review — "3. Type consistency"

- **A reused variable is checked by its binding, not its name.** For a test
  step that reuses a variable or fixture from an existing test file, open where
  it is bound (the file it reads, the fixture's definition) before writing the
  assertion. A negative assertion (`doesNotMatch`, `not in`) against the wrong
  target passes forever, so until the binding is confirmed, do not count it as
  a change detector.
