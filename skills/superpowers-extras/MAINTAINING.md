# Maintaining superpowers-extras

For whoever changes these rules. Applying them never needs this file.

- **Where a rule goes.** In `references/<skill>.md`, under a heading that names
  the base section it adds to or amends. `SKILL.md` holds no rules: it is read
  in full with any of the ten skills. The ten names in its description, the rows
  of its table and the files in `references/` must be the same set
  (`tests/test_superpowers_extras_layout.py`).
- **Why a separate skill.** A user skill with the SAME name does **not** shadow
  a plugin skill — both stay in the list side by side (verified 2026-09-01).
  That is why this is a separate `-extras` skill rather than a copy of each
  original.
- **Local only.** The rules are not contributed upstream, by decision. This
  skill is their canonical home: when a plugin update replaces the base skills,
  they survive and stay applicable as long as the sections they reference still
  exist. If a base skill is restructured enough that a rule no longer maps onto
  it, fix the rule here rather than editing the plugin cache.

## Base versions

`references/brainstorming.md` was mapped onto plugin v7.1.0 on 2026-12-25
(claude-config issue #377). In the other nine files, a heading that names a base
section uses a plugin v7.0.x name; every section name that those headings put in
quotation marks was still in v7.1.0 on that date. Where v7.0.0 and v7.0.1 differ, both are given.

## Provenance

- Observations #1–#5 in the task-observer log, actioned 2026-09-01; observations
  #7–#15, #17, #20, #21, #28–#30, #35–#37, #39, staged 2026-09-07 and revised
  2026-09-10. Staging is not evidence of live installation.
- The subagent-driven-development file comes from claude-config issue #205
  (2026-10-13) and quotes plugin v7.0.0. The rules added for claude-config issue
  #215 (2026-10-19) were written against plugin v7.0.0.
- Additions from the multi-source observation reviews of 2026-10-19 (never
  installed, re-applied here), 2026-10-26 (re-applied here) and 2026-10-31 are
  keyed by source workspace and observation number in each run's report
  (`skill-observations/skill-updates/<run>/REVIEW.md` in the task-observer
  workspace).
- Later changes: the commits that touched this directory.
