# Positive control before reporting a negative result — 음성 결과 보고 전 양성 대조 (전역)

> 매 세션 로드되는 `claude-md/global-guidance.md`에서 분리한 상황별 지침이다. 전역 지침에는 언제 이
> 파일을 읽을지와 핵심만 남겼다. 정본 관계는 이 파일 마지막 문단을 따른다.

**Trigger**: when about to report a **negative result** obtained with instrumentation you built — "not reproduced", "no difference", "0 hits", "no impact", "no problem" (재현 안 됨 / 차이 없음 / 0건 / 영향 없음 / 문제 없음).

1. **First show that the instrumentation can catch a positive.** Make one known-positive input and confirm the same script turns red. If you cannot make one, write "detection ability unconfirmed" (검출 능력 미확인) **on the same line as the result**. A negative result without a positive control is silence, not a finding.
2. **Print the premise variables in the same output as the verdict.** Print whether what you meant to change actually changed — pid, mtime, register readback, config readback — next to the result. A negative result without its premise printed is indistinguishable from "the target never moved".
3. **Before using a count or an absence as evidence, confirm the matcher catches a real instance.** If `grep -c` returned 0, first check that the pattern catches one known instance. If the vocabulary does not match the target, 0 is meaningless, not absence.
4. **Validate the measurement before building an explanation.** When a result appears, an interpretation comes to mind first, but plausibility is no substitute for verification. First answer "what would have to be true for this number to be meaningless?".
5. **Do not downgrade already-established evidence because it does not fit the hypothesis.** If you reproduced the phenomenon under controlled conditions, that is a reproduction. Not seeing it on the path you assumed is a reason to fix the assumption, not to shave the evidence.

**Not applicable**: immediately checkable results of a single command; the user asserted the absence and only asked for execution.

The canonical version of the same contract is `skills/superpowers-extras/references/verification-before-completion.md`. If the two disagree, follow that file.
