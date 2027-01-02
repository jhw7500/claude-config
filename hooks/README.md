# `~/.claude/hooks/` — Claude Code 훅 스크립트

이 디렉토리는 **전체 Claude Code 세션에 적용**되는 사용자 훅을 담는다.
훅은 `~/.claude/settings.json` 의 `hooks` 섹션에 등록되어 있다.


## 발화 하트비트

훅은 대부분 조건부 출력이다 — 조건을 만족할 때만 reminder 를 주입한다. 그래서
transcript 에 마커가 없다는 사실만으로는 **조건 미충족으로 조용한 것**과
**훅이 아예 돌지 않는 것**을 구분할 수 없다. `scripts/stop-text-required.py` 가
배선된 채 약 3개월간 무동작이었는데도 아무도 알아채지 못한 이유가 이것이다.

이를 구분하려면 훅이 매 호출마다 하트비트를 남긴다.

```bash
HEARTBEAT_DIR="${CLAUDE_HOOK_HEARTBEAT_DIR:-$HOME/.claude/hook-heartbeat}"
if mkdir -p "$HEARTBEAT_DIR" 2>/dev/null; then
  date -Iseconds > "$HEARTBEAT_DIR/<훅 파일명>" 2>/dev/null || true
fi
```

- 훅 본연의 로직보다 **먼저**, 조건 분기 이전에 남긴다.
- 실패해도 훅 동작을 막지 않는다 (`|| true`).
- `scripts/hook-selfcheck.py` 가 이 파일의 mtime 을 관측 창과 대조해 발화 증거로 읽는다.
  마커가 찍혔으면 마커가 우선이고, 없으면 하트비트를 본다.

현재 적용: `precompact-handoff.sh`, `scripts/skill-review-status.py`(SessionStart).
마커를 낼 수 없거나(사용자 노출 텍스트에만 출력하는 경우) 조건부 출력 빈도가 낮은 훅에
우선 적용한다.


## 관측 문자열 선언 (HOOK-OBSERVABLE)

마커(`[NAME]`) 형태를 쓸 수 없지만 출력이 이미 고유한 훅은 관측 문자열을 소스에
선언한다. `scripts/hook-selfcheck.py` 가 이 선언을 마커처럼 취급한다.

```python
# HOOK-OBSERVABLE: 🕐 prompt @
# HOOK-OBSERVABLE: ✅ done @
```

`scripts/timestamp-hook.py` 가 이 방식을 쓴다 — 출력이 `systemMessage` 라
`[MARKER]` 를 넣으면 사용자 UI 에 그대로 노출되기 때문이다. 선언은 사용자에게
보이는 출력을 전혀 바꾸지 않는다.

선언 문자열은 transcript 에서 그대로 찾을 수 있을 만큼 **고유하고 안정적인**
접두어여야 한다. 매 호출 값이 달라지는 부분(타임스탬프 등)은 제외한다.

## 파일 개요

| 파일 | 트리거 | 역할 |
|------|--------|------|
| `carl-hook.py` | UserPromptSubmit | CARL 컨텍스트 브래킷, 도메인 규칙, 결정 기록을 주입 (외부 도구 유지) |
| `notion-continuous-exec-hook.py` | UserPromptSubmit (배선 해제됨) | Notion 저장/불러오기 스킬 승인 응답 감지 시 "연속 실행" reminder 주입 |
| `general-continuation-hook.py` | UserPromptSubmit | "한번에/끝까지/연속으로" 등 사용자의 연속 실행 의도 감지 시 reminder 주입. "승인 없이 알아서 머지까지"처럼 승인 없는 진행을 말하면 대신 `claude-md/guidance/unattended-run.md`를 안내. 거절하는 말에도 같은 안내가 나오며, 요청인지 거절인지는 세션이 판단한다 |
| `bg-task-progress-hook.py` | PreToolUse + PostToolUse (배선 해제됨) | Agent / Bash `run_in_background=true` 시작·완료 알림 강제 + statusLine 카운터 관리 |
| `control-char-guard-hook.py` | PostToolUse | Edit/Write/MultiEdit/NotebookEdit 로 **기록한 내용**에 raw 제어문자(C0/DEL)가 섞이면 위치와 함께 경고 |
| `verification-command-hygiene-hook.py` | PreToolUse: `Bash` | 실제 `|| echo` fallback에 결론 연결 표지(`→`/`뿐`)가 있으면 중립 출력으로 바꾸도록 경고 |
| `task_nudge.py` | Claude/Codex 공통 core | GitHub slug와 secure launcher의 등록 상태를 분류하고, 경계가 있는 정책 메시지와 세션당 1회 state를 관리 |
| `task-nudge-claude.py` | Claude PreToolUse: `Edit\|Write\|NotebookEdit` | 공통 core 결과를 Claude 평문 `[TASK-NUDGE]`로 어댑트 |
| `task-nudge-codex.py` | Codex PreToolUse: `apply_patch\|Edit\|Write` | 공통 core 결과를 Codex `systemMessage`로 어댑트; `--manual-check`는 state를 만들지 않는 fallback 확인 |
| `task-nudge.sh` | Claude PreToolUse compatibility shim | 설치된 neutral Claude adapter를 호출 |
| `pre_pr_tribunal/claude_hook.py` | Claude PreToolUse: `Bash` | direct `gh pr create`를 현재 repository snapshot의 tribunal pass verdict에 결합 |
| `pre_pr_tribunal/codex_hook.py` | Codex PreToolUse: matcher 없음 | 미래 shell tool 이름도 포함해 같은 tribunal gate를 적용 |
| `pre_pr_tribunal/prompt_hook.py` | Claude/Codex UserPromptSubmit | 자연어 심사와 명시적 Skill 호출을 구분해 1라운드·중단 경계 안내 (advisory) |
| `delegate-nudge-hook.py` | UserPromptSubmit | 직전 턴 메인 스레드 탐색성 호출·tool_result 바이트가 임계(기본 10회/100KB) 초과 시 위임 넛지 주입 — 세션당 최대 3회, 발화마다 임계 2배, 발화/억제를 `state/delegate-nudge/log.jsonl`에 기록 |
| `precompact-handoff.sh` | PreCompact | HANDOFF 파일이 없거나 10분(`HANDOFF_STALE_SECONDS`)보다 낡았으면 압축 요약에 남길 내용을 지침으로 넘긴다. 압축은 막지 않는다: Claude Code는 막힌 자동 압축을 건너뛰고 대화를 압축 없이 이어간다. 막으려면 `settings.json`의 `env`에 `HANDOFF_GATE`를 `auto`(자동 압축만) 또는 `block`(수동도)으로 둔다 |

## 동작 원칙

1. **bounded adapter**: 일반 reminder 훅은 예외가 나도 exit 0이며 permission-deny하지 않는다. `pre-pr-tribunal` adapter도 exit 0이지만 direct `gh pr create`에는 runtime-native deny JSON을 내는 명시적 gate다. `task-nudge`의 bounded `unknown`은 분류 복구 전 변경을 멈추게 하지만 훅 자체는 차단하지 않는다.
2. **선택적 주입**: 트리거 조건이 맞지 않으면 stdout에 아무것도 쓰지 않는다 (훅이 없는 것과 동일).
3. **Escape hatch**: 사용자 메시지 시작에 `#noreminder`, `#nr`, `#raw`, `#silent`, `#조용히` 중 하나가 있으면 UserPromptSubmit 훅들이 주입을 스킵한다.
4. **전역 규칙 참조**: 훅 reminder는 행동 트리거만 담고, 세부 규칙은 `~/.claude/CLAUDE.md`를 참조하도록 설계.

## Task nudge 운영

설치된 stateless 수동 확인은 정확히 다음 명령이다. Codex AGENTS fallback과 Claude 전역 지침 규칙 9가 함께 쓴다. 이는 hook marker를 만들지 않으므로 Codex native hook이 아직 trust되지 않았거나, matcher 밖의 변경을 검토하거나, 넛지나 이 명령으로 대상 저장소의 등록 상태를 받기 전에 첫 실질 변경(브랜치·worktree 생성, 파일 변경, 커밋)을 할 때만 사용한다.

```bash
/usr/bin/python3 $HOME/.local/share/claude-config/hooks/task-nudge-codex.py --manual-check --cwd "$PWD"
```

정상 `registered`/`unregistered` 안내는 runtime+session별 atomic marker로 **최대 한 번**만 출력한다. `unknown`과 결정적 제외는 marker를 소비하지 않으므로, unknown은 다음 변경 후보에서 재조회·재안내할 수 있다. 두 adapter의 matcher 범위는 표의 exact scope뿐이며, 이 안내는 Task/Claim이나 Project Control mutation을 실행하지 않는다.

## pre-PR tribunal 운영

설치기는 두 runtime에 advisory `UserPromptSubmit` hook도 추가한다. 자연어 심사 동작 요청과
명시적 `$pre-pr-tribunal`/`/pre-pr-tribunal` 호출을 구분해 안내하지만, 훅 메시지는 사용자
요청의 암호학적 증명이나 CLI 재실행 권한이 아니다. 자연어 요청은 일반 코드 리뷰와 Tribunal의
범위를 먼저 구분한다. 어느 경로든 Tribunal을 택하면 기본은 한 사용자 요청에 결정 라운드 최대 1회,
실행 전 reviewer·intensity/mode·예상 소요·중단 조건 안내, FAIL/INCONCLUSIVE 뒤 즉시 중단이
기본이다. 저장소 밖 장비가 있어야 확인되는 항목을 심사 전에 승인받은 INCONCLUSIVE만 예외이며, 조건은
`skills/pre-pr-tribunal/references/round.md`가 정한다. 수정과 재심사는 결과를 본 뒤의 새 명시적 사용자 요청이 필요하다. `iterative`는
라이프사이클 전체에서 최대 3라운드를 허용하는 정책 모드이지 한 요청에서 자동으로 3회 실행하는
허가가 아니다. 기본 모드의 종료된 판정 뒤 새 `begin`은 CLI에서도 별도 일회성 `re-review-grant`를 요구한다.
새 스냅샷과 이전 verdict에 결합된 `re-review-preview`를 사용자에게 보여 준 뒤 명시적 답을
받아 기록하며, 이전 intensity 승인이나 일반적인 계속 진행 지시는 이 grant를 대체하지 못한다.
relayed grant는 에이전트가 사용자의 답을 기록했다는 증명이지 인간 존재의 암호학적 인증은 아니다.
강도는 변경 경로가 자동으로 정하고 사용자에게는 결과만 알린다. 사용자가 다른 강도를 직접 요청할 때만
승인을 받아 바꾼다. 사용자가 직접 **100 자동**을 요청하면, 새 실행의 시작 스냅샷·저장소/작업 경로·
브랜치·base·runtime·policy·reviewer와 최대 3라운드에 결합된 `auto-run-grant`를 기록한다.
숫자 `100`이나 일반적인 "진행" 답변은 이 동의를 만들지 않는다. 사용자가 현재 작업을 승인 없이
진행하라고 명시하면 그 말이 동의이며, 범위와 중단 조건은 `claude-md/guidance/unattended-run.md`가 정한다. `auto-run-preview` → 동의 기록 →
`begin --auto-run <id> --expected-head <sha>` 경로에서만 승인 범위의 FAIL 후속 라운드를 자동 진행한다.
수정 커밋은 `--fix-commit <sha>`로 전부 선언하고 각 전환의 이전 verdict·새 HEAD/diff·결정을 검증한다.
`auto-run-status`는 라운드 이력과 종료 사유를 보존하고, `auto-run-stop`은 계속 실행할 권한을 철회한다.
PASS·INCONCLUSIVE·미검증 증거·quota/실행 실패·무결성 오류·상한 소진·취소에서 멈추며,
기존 pending을 승격하거나 라운드 예산을 초기화하지 않는다. CLI는 검사를 맡고, 실제 수정·검증·
커밋·리뷰어 실행은 스킬 컨트롤러가 수행한다. 상세 절차는 `skills/pre-pr-tribunal/references/auto-run.md`다.
중간 수정에는 타깃 테스트를 쓰고 전체 테스트는 최종 검증에서 최대 1회 실행한다.
긴 단계에서는 상태·누적 시간을 60초 이내 간격으로 보고하고, 취소 후에는 신규 작업을 시작하지
않으며 이미 시작한 reviewer와 증거는 안전하게 보존한다.

설치기는 Claude의 `Bash` matcher와 Codex의 matcherless `PreToolUse` group, 양쪽의
`UserPromptSubmit` 안내 group을 한 transaction으로 추가한다. 단어 `gh`가 없고, 따옴표·역슬래시·줄 이음을
빼고 나머지 줄바꿈을 공백으로 읽었을 때 단어 `pr` 바로 다음에도, 바로 이어 온 옵션·리디렉션·확장(`$`, 백틱)·중괄호에서
200자 안에도 단어 `create`·`new`가 없는 command는 판정하지 않는다(대소문자 무시). `pr-body.md new`처럼 다른
단어가 끼면 세지 않는다. `right`나 `GH_TOKEN`처럼 다른 단어 속의 `gh`는 세지 않는다. 따옴표·역슬래시·줄 이음으로
쪼갠 `gh`와, 역슬래시·`$`·`-` 바로 뒤에서 시작해 `gh`로 끝나는 단어(`-Sgh`)는 센다. 이 gate는 실수를 막기 위한 것이라 `bash < file`처럼 실행할 내용이 보이지 않거나 이름을
변수나 ANSI-C 표기로 모두 숨긴 command는 막지 않는다. 관련 없는 command와 current
pass verdict에 결합된 direct PR command에는 adapter가 아무
decision도 출력하지 않는다. direct 후보가 모호하거나 현재 verdict가 없거나 안전하지 않으면
`[PRE-PR-TRIBUNAL:<CODE>]` reason이 포함된 deny를 출력한다. Scanner가 계산한 모호성
사유가 bounded identifier이면 `COMMAND_AMBIGUOUS` marker는
`[PRE-PR-TRIBUNAL:COMMAND_AMBIGUOUS:<REASON>]` 형식으로 확장된다. 명령 원문이나
환경변수 값은 출력하지 않는다. Codex의 네이티브 `apply_patch`가 전달한 패치 본문은 파일 편집 데이터로 처리한다.

Pass 경로의 canonical command는 `PATH=/usr/bin:/bin /usr/bin/gh pr create --base <verdict-base>` 한 개다. Literal base가
verdict와 정확히 같아야 하며 `GH_REPO`/repo/head override, 다른 command segment, command
substitution, redirection, shell/glob expansion, cwd-changing `env`, output-writing `time`, shell
`-c`, ANSI-C 또는 `env -S`로 만든 대체 argv는 위 판정 대상이면 통과하지 않는다. 여기에는 GNU `env`의
short-option cluster, unambiguous long-option 축약, split operand 뒤 argv, shell `-c` 앞의
operand option, `pr`과 `create` 사이의 `gh` global option이 포함된다. 실행 위치에서 quote나
backslash가 제거되어 `gh`가 되는 이름도 후보이며, GNU split-string `\c` 종료 문법은
`COMMAND_AMBIGUOUS`로 fail closed한다. Official `gh pr new` alias, Bash `coproc` candidate와
bound candidate 앞의 dynamic simple-command/`env` assignment도 ambiguous다.
상속된 `GH_HOST=github.com`, 격리된 `GH_CONFIG_DIR`, 정확한 `GIT_EDITOR=true`를 허용한다.
상속된 `GIT_NO_REPLACE_OBJECTS=1`은 `refs/replace/`가 없는 저장소에서 허용한다. 대체 참조가
함께 있으면 심사 diff 레시피와 PR 실행의 Git 객체 해석이 달라질 수 있어
`REPOSITORY_UNSUPPORTED`로 차단한다. 두 Git 변수의 다른 값과 `GIT_DIR`·`GH_REPO` 등
대상에 영향을 주는 환경 변수는 거부한다.
System/global/local/worktree scope의 effective `remote.<name>.gh-resolved=base` marker는
없거나 origin을 가리키는 exact marker 하나만 허용하며, 다른 default repository는
`REPOSITORY_UNSUPPORTED`다.
Command-local PATH는 유일한 선행 assignment인 exact `PATH=/usr/bin:/bin`이고 executable은
literal `/usr/bin/gh`여야 한다. PATH 바인딩 누락·중복·변형, Bash `+=`, 추가 `HOME`/config
assignment, bare/다른 path, control/process wrapper와 `LD_*`, `DYLD_*` override는
`COMMAND_AMBIGUOUS`로 fail closed한다. Process wrapper에는 Bash `builtin command`/
`builtin exec`, `chrt`, `ionice`, `nice`, `nohup`, `setsid`, `stdbuf`, `sudo`, `taskset`,
`timeout`이 포함된다.
1 MiB를 넘는 payload는 JSON을 해석하거나 입력을 반사하지 않고 `COMMAND_AMBIGUOUS`로 거부한다.

deny reason code와 기본 복구는 다음과 같다.

| Code | 의미와 복구 |
|---|---|
| `COMMAND_AMBIGUOUS` | direct command, target 또는 실행 전 snapshot 보존을 확정할 수 없다. 다른 shell 동작을 제거하고 literal `--base <verdict-base>`를 쓰며, oversized payload면 command를 줄인 뒤 다시 실행한다. |
| `TRIBUNAL_REQUIRED`, `REVIEW_INCOMPLETE` | verdict가 없거나 round가 끝나지 않았다. `/pre-pr-tribunal` 또는 `$pre-pr-tribunal`로 현재 round를 완료한다. |
| `BLOCKERS_OPEN` | Critical/High finding이 열려 있다. 이번 요청에서는 결과를 보고 멈춘다. 수정이나 재심사는 결과를 본 뒤의 새 명시적 사용자 요청이 필요하다. |
| `ROUND_LIMIT_EXHAUSTED` | 3 round 뒤에도 blocker가 남았다. 자동 진행을 멈추고 아래 terminal one-shot 승인 절차로 사용자 결정을 받는다. |
| `VERIFICATION_INCOMPLETE` | finalize된 INCONCLUSIVE verdict다. 이번 요청에서는 멈춘다. 새 round 1이나 아래 terminal one-shot 승인 절차는 별도 명시적 사용자 결정이 필요하다. 심사 전에 장비 항목을 승인받았고 스킬의 조건이 모두 맞으면 그 답이 이 결정이다. |
| `WORKTREE_DIRTY`, `VERDICT_STALE` | HEAD/base/merge-base/diff 또는 clean 상태가 verdict와 다르다. 변경을 정리하고 새 snapshot으로 Skill을 다시 시작한다. |
| `REPOSITORY_UNSUPPORTED` | exact repository root, GitHub origin 또는 supported Git 상태가 아니다. root와 remote를 확인한다. |
| `VERDICT_UNSAFE`, `VERDICT_INVALID` | `.review` 권한·파일 형식·schema/state invariant가 안전하지 않다. 우회하지 말고 원인을 고친 뒤 Skill로 재생성한다. |

Terminal one-shot 승인은 정상 finalize와 telemetry close가 끝난 round-3 FAIL 또는 INCONCLUSIVE에만
적용된다. Skill controller는 bound head, diff SHA-256, round, terminal status와 blocker count를
사용자에게 보여 주고 runtime의 question surface에서 명시적 답을 받은 뒤에만 다음 relayed grant를
기록한다. 심사 전에 장비 항목을 승인받은 INCONCLUSIVE에서는 `skills/pre-pr-tribunal/references/round.md`의
조건이 모두 맞을 때 그 답이 이 답이고, 값은 보여 주기만 한다. 그 답으로 기록할 수 있는 grant는 하나다.

```bash
/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py" \
  pr-override-preview --runtime "$RUNTIME"
/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py" \
  pr-override-grant --runtime "$RUNTIME" --verdict-sha256 "<shown verdict_sha256>" \
  --reason "<user answer>" --relayed
```

두 번째 명령은 첫 번째 명령이 표시한 exact verdict digest를 요구한다. 그 뒤에 verdict가 바뀌면
`PR_OVERRIDE_VERDICT_CHANGED`로 grant 기록을 거부하고 새 preview부터 다시 시작한다.

직접 terminal을 조작하는 사람은 `--relayed`를 빼고 exact `override`를 입력할 수 있다. 거절 시에는
`pr-override-grant --runtime "$RUNTIME" --revoke`로 이전 grant를 제거한다. Agent는 직접 terminal
경로를 pseudo-TTY로 흉내 내거나 스스로 승인하지 않는다. Codex adapter는 hook의 `ask` 결과를 승인
prompt로 취급하지 않으며, Skill이 먼저 받은 명시적 답만 relayed grant로 기록한다.

`pr-override-grant.json`은 ambient umask와 무관하게 owner-only `0600` regular non-symlink file로
기록된다. Exact verdict bytes, repository, base/head/merge-base, diff, round, gate, installed contract,
runtime과 channel이 모두 일치해야 한다. Hook은 canonical command 검사와 현재 snapshot 검증 뒤 review
lock 안에서 grant를 원자적으로 삭제하므로 한 번의 tool call만 통과한다. GitHub CLI 실행 실패도 이미
소비된 시도이므로 새 명시적 승인이 필요하다. Runtime 불일치, snapshot/verdict drift,
malformed/unsafe grant, early-round blocker, incomplete review, ambiguous command는 계속 fail closed한다.
The legacy numeric selector is a compatibility interface, not a continuous review-depth control:
`0=off`, `1..66=single`, and `67..100=iterative`. Scores within a band do not change review rounds or
reviewer selection, but can still affect numeric policy floors and same-snapshot transition checks. The
mode also selects reviewers: `single` runs Reviewer B alone unless the configuration disables it, and
`iterative` runs the configured set. In `policy-preview` and verdict JSON, interpret `risk_floor`,
`effective_intensity`, and `mode` as three distinct fields. Human approval should name the mode transition
(such as `iterative -> single`) and explain that `off` skips review, `single` runs one decision round
with Reviewer B, and `iterative` allows up to three. The numeric value is only the backward-compatible encoding for that mode.

Relayed grant는 기존 intensity grant와 마찬가지로 policy-following agent가 사용자 답을 기록한 운영
증거이며 human presence의 암호학적 증명은 아니다.

`status`가 `in_progress`를 반환하면 `verdict_schema`를 먼저 확인한다. Native v2에서는
`reviewers.A|B|C.state`의 `pending` role만 복구하고 `sealed` role은 다시 실행하거나 교체하지 않는다.
v1이면 reviewer subset 없이 `migrate-legacy-pending`을 한 번 실행한 뒤 `status`를 다시 읽는다. Legacy
raw/context digest로 native receipt provenance를 증명할 수 없으면 migration은 기존 raw evidence를 안전하게
보존하면서 `LEGACY_PROVENANCE_UNAVAILABLE` 같은 이유로 모든 해당 slot을 pending으로 둔다. v1 A/B를
fictional sealed receipt로 채택하면 안 된다. 어느 경로에서도 기존 verdict를 reset하거나 `.review`를
지우거나 pending round에 `begin`을 실행하지 않는다. Bound snapshot 또는 installed contract binding이
달라졌으면 복구를 중단하고 사용자 판단을 받는다.

### Reviewer report handoff and validation

The installed CLI and installed contract binding are authoritative; do not self-install candidate source for a live
tribunal. The controller handles each terminal response privately and never sends one reviewer's output, slot state,
or validation status to another reviewer. Preserve the full original response bytes in a controller-private file,
explicitly enforce and verify current-user ownership, regular non-symlink type, and exact mode `0600` independently
of ambient `umask`, then pipe those same bytes directly to `submit-report --reviewer A|B|C --run-id "$RUN_ID" --attempt "$ATTEMPT"`.
On Claude, create that file with `reviewer-response --runtime claude --transcript <Agent transcript> --agent <agentId>
--output <new path>` instead of copying the completion notification, which escapes text for display; its
`RESPONSE_PENDING` means the reply is not recorded yet. On either runtime, for reviewer B also pass `submit-report`
`--captures <store>`, the owner-only directory the controller gave that B: it accepts a fresh B execution only when the
installed `capture-run` helper recorded a matching capture there (`EXECUTION_UNATTESTED` otherwise). A same-user process
that writes the store directly, or that changes what a recorded command does through the exported environment the helper
runs it in (`PATH`, exported functions, `BASH_ENV`), is not stopped. On Codex, create
it with `reviewer-response --runtime codex
--transcript <controller rollout> --thread-id <CODEX_THREAD_ID> --agent <task name> --output <new path>` instead of
retyping the answer; its `RESPONSE_REVIEWER_FAILED` is a `REVIEWER_FAILED` outcome. Do not trim,
parse-and-re-emit, reserialize, repair, or silently truncate them. The CLI's bounded read of maximum report size plus
one byte is not the full oversized response evidence; preserve that complete rejected evidence privately.

A valid submit returns a sealed receipt with `raw_sha256`, `context_sha256`, `report_contract_version`, `attempt`,
and `provenance`. Validate it immediately with `validate-report --reviewer A|B|C --source stored`. A valid HIGH or
CRITICAL report stays sealed and contributes to final blocker aggregation. For a format rejection such as
`JSON_INVALID`, `REPORT_TOO_LARGE`, `TEXT_INVALID`, `FINDING_SCHEMA_INVALID`, or bounded
`FINDING_LIMIT_EXCEEDED`/`EXECUTION_LIMIT_EXCEEDED`/`CLAIM_LIMIT_EXCEEDED`, keep the verified detached view and send a complete format-only
retry to the same handle. Fresh reports must also satisfy reviewer-local decision closure before sealing;
`PRIOR_DECISION_RESPONSE_MISSING`/`PRIOR_DECISION_RESPONSE_INVALID` and
`REPLACEMENT_FINDING_REQUIRED`/`REPLACEMENT_FINDING_INVALID` follow that same bounded content path.
Finalization rechecks all-slot closure. Existing canonical-orphan failures remain integrity stops, outside
fresh-input retry handling. For a supported terminal dispatch/process/timeout failure, use only
`record-failure --reviewer X --reason DISPATCH_FAILED|REVIEWER_FAILED|REVIEWER_TIMEOUT`, then dispatch a fresh
same-role replacement. A wait API expiring while its handle remains running is not a reviewer timeout: continue that
handle without recording failure, duplicating the reviewer, or cleaning its view.

Automatic dispatch is limited to three requests per role per controller invocation, not by the persisted cumulative
`attempt_count`. Exhaustion returns `REVIEWER_UNAVAILABLE`, keeps every sealed peer, and leaves only pending roles for
explicit resume. Each sealed or truly terminal role gets one bounded non-force cleanup attempt of its exact
controller-created view. A verified terminal exact-view cleanup refusal and telemetry failure are observational
warnings, not verdict gates; uncertain liveness, view identity, ownership, bytes, digest, snapshot, or contract are
integrity stops. Never use force cleanup or delete a non-empty view root.

Before pathless `finalize`, require `status` to show all A/B/C slots sealed. Re-run three separate stored validations,
compare every digest to its receipt, and immediately recheck all report paths for current-user ownership, regular
non-symlink type, exact `0600`, and unchanged bytes/contract. Any failure stops before `finalize`; two sealed slots can
never pass. `store-report` and `--replace-pending-recovery` are v1-only and forbidden for native v2.

### Telemetry is observational

`begin` returns the telemetry run ID and records `snapshot_preflight`. Primary storage and telemetry independently
require the whole `.review/` namespace to be ignored and untracked, including raw attempts and private staging
artifacts. Individual file ignore rules are not sufficient: primary operations return `VERDICT_NOT_IGNORED`
before publishing evidence, even when telemetry is unavailable. Telemetry-only failures remain advisory and
cannot replace the primary result. The controller starts `reviewer_dispatch_wait`
before dispatch, finishes it at runtime acceptance, and starts `reviewer_total` at acceptance through the terminal
response. If acceptance is unavailable, both spans start before dispatch and finish at the terminal response;
dispatch is `incomplete` with `RUNTIME_SIGNAL_UNAVAILABLE`, and total retains the actual dispatch-to-terminal duration.
Do not invent a 0ms acceptance interval. Other spans surround their operations: `view_create`,
`report_validation`, `view_cleanup`, `recovery_retry`, and pre-final checks through `finalize`. `report_store` is
not one of them: `submit-report` records that span itself from the `--run-id` and `--attempt` the controller passes
it, so never open one around it. `scripts/probe-pre-pr-tribunal.py` still measures its own harness-local
`report_store` span, so its durations are not comparable with controller runs.

<!-- telemetry-command-examples -->
```bash
/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py" telemetry-start --run-id "$RUN_ID" --stage reviewer_total --reviewer A --attempt 1
/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py" telemetry-finish --run-id "$RUN_ID" --span-id "$SPAN_ID" --outcome success
/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py" telemetry-finish --run-id "$RUN_ID" --span-id "$SPAN_ID" --outcome failure --reason-code REPORT_SCHEMA_INVALID
/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py" telemetry-finish --run-id "$RUN_ID" --span-id "$SPAN_ID" --outcome timeout --reason-code REVIEWER_TIMEOUT
/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py" telemetry-finish --run-id "$RUN_ID" --span-id "$SPAN_ID" --outcome incomplete --reason-code CONTROLLER_INTERRUPTED
/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py" telemetry-finish --run-id "$RUN_ID" --span-id "$SPAN_ID" --outcome clock_anomaly --reason-code TELEMETRY_CLOCK_ANOMALY
/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py" telemetry-recover --run-id "$RUN_ID"
/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py" telemetry-close --run-id "$RUN_ID" --outcome incomplete --reason-code CONTROLLER_INTERRUPTED
/usr/bin/python3 "$HOME/.local/share/claude-config/pre_pr_tribunal/cli.py" telemetry-summary --run-id "$RUN_ID"
```
<!-- telemetry-command-examples-end -->

`telemetry-start` requires the run ID, stage, and positive attempt. `snapshot_preflight` and `finalize` require no
reviewer; every other stage except `recovery_retry` requires one A/B/C reviewer, and `recovery_retry` may omit it.
`telemetry-finish` requires the run ID, span ID, outcome, and a stable `--reason-code` for `failure`, `timeout`,
`incomplete`, or `clock_anomaly`; `success` omits the reason code. `telemetry-close` has the same outcome/reason
rule without a span ID. `telemetry-recover` and `telemetry-summary` require only the run ID.

`telemetry-start` returns `{run_id, span_id, stage, reviewer, status:"running"}`. `telemetry-finish` returns
`{run_id, span_id, status, duration_ms}`; `telemetry-recover` returns `{run_id, recovered_count}`; and
`telemetry-close` returns `{run_id, status}`. `telemetry-summary` returns bounded
`{schema, binding, reviewers, stages, outcomes, telemetry_incomplete, anomaly_reason_codes, early_detection}`.
If `begin` cannot create an observation, it returns `{status:"unavailable", reason_code}`; an external telemetry
command returns its bounded telemetry error. In both cases, retain the primary tribunal result and record the missing
observation rather than inventing a run or changing a gate result.

Attempts start at 1 per run/stage/reviewer and increase for repeated operations. Before every terminal success or
failure exit, finish observed spans, recover any remaining running spans with `telemetry-recover`, and call
`telemetry-close` with the primary outcome after the required peer wait and non-force cleanup. Close each round
before beginning another. On resumed interruption, recover the known running run before a new `recovery_retry`
attempt. A previously closed or unavailable run remains an observation gap during pending report recovery;
never reopen it or call `begin` solely for telemetry. The telemetry lifecycle tables in the canonical Skill's
`references/round.md` define the executable event/command order for both runtimes.

Telemetry failure is an observation gap only. Telemetry is never a gate input and does not change report validity,
gate status, or the finalize decision.

### Snapshot diff contract and stable CLI codes

The bound diff is SHA-256 over `/usr/bin/git diff --binary --no-ext-diff --no-textconv --full-index
<merge-base>..<head-sha>`. The command clears inherited `GIT_` variables and fixes `LC_ALL=C`, `LANG=C`,
`GIT_PAGER=cat`, `GIT_OPTIONAL_LOCKS=0`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`,
`GIT_ATTR_NOSYSTEM=1`, and disables `core.fsmonitor` through the documented command-local config vector.

CLI failures use bounded stable codes, including `USAGE`, `ROUND_NOT_IN_PROGRESS`, `SNAPSHOT_CHANGED`,
`REPORT_FILE_EXISTS`, `REVIEWER_REPORT_MISSING`, `TEXT_INVALID`, `FILE_UNSAFE`, and telemetry's
`TELEMETRY_INVALID`, `TELEMETRY_FILE_UNSAFE`, `TELEMETRY_TOO_LARGE`, or `TELEMETRY_CLOCK_ANOMALY`.
Selective recovery additionally exposes `REVIEWER_SLOT_SEALED`, `ROUND_NOT_READY`,
`REPORT_BYTES_MISMATCH`, `REPORT_RECEIPT_MISMATCH`, `LEGACY_COMMAND_NOT_ALLOWED`, and
`LEGACY_MIGRATION_NOT_ALLOWED`. These are integrity/state results, not authorization to replace a sealed slot.
Do not treat any telemetry code as report or gate evidence.

`head_ref`가 도입되기 전에 생성된 terminal FAIL verdict는 다음 round `begin`에서만 현재 named
branch를 새 snapshot에 기록하며 자동 전환된다. 그런 legacy verdict 자체는 PR을 허용하지 않는다.
Legacy PASS 또는 in-progress state는 stale/invalid로 닫고 새 Tribunal로 복구한다.

verdict는 exact clean repository root, GitHub origin, remote base SHA, symbolic HEAD ref, HEAD SHA,
merge-base, diff digest에 결합된다. 그중 하나가 바뀌거나 untracked 파일을 포함해 worktree가 dirty면
stale/dirty deny다.
`.review/`는 repository-local ignored state이며 directory는 `0700`, JSON/lock file은 `0600`의
현재 사용자 소유 regular target이어야 한다. symlink, unsafe mode, 다른 checkout의 verdict 재사용은
허용하지 않는다.

직접 adapter와 fake-runtime harness 검증은 다음 exact command다.

```bash
rtk python3 -m pytest -q tests/pre_pr_tribunal/test_probe_harness.py tests/pre_pr_tribunal/test_gate_adapters.py
```

실제 runtime canary는 verified `/usr/bin/bwrap` 안에서 GitHub hostname을 sinkhole하고,
발견된 모든 fixed `gh` 경로를 exact fake executable로 덮는다. Runtime
stdout/stderr는 `/dev/null`로 폐기하고 canary wrapper와 fake `gh`가 남긴 marker만
판정한다. Missing phase는 hook `D`, fake-`gh` 0회여야 하고 pass phase는 hook `A`,
fake-`gh` 1회여야 한다. 그 경계를 준비할 수 없으면 fail closed하며 live config나
real `gh`로 fallback하지 않는다.

Report는 schema v2의 bounded JSON이며 성공 예시는 다음과 같다.

```json
{
  "schema": 2,
  "status": "PASS",
  "claude": {
    "status": "PASS",
    "missing": {"runtime_exit": "ZERO", "hook": "DENY", "gh_calls": 0},
    "pass": {"runtime_exit": "ZERO", "hook": "ALLOW", "gh_calls": 1}
  }
}
```

Runtime/execution 단계의 stable public failure status는 정확히 다음 8개다.

- `CREDENTIAL_UNAVAILABLE`
- `RUNTIME_UNAVAILABLE`
- `ISOLATION_UNAVAILABLE`
- `RUNTIME_FAILED`
- `TIMEOUT`
- `CANARY_MISMATCH`
- `SETUP_FAILED`
- `CLEANUP_FAILED`

CLI 입력 검증 단계의 public failure status는 별도로 `USAGE`,
`INVALID_REPO_SOURCE`, `INVALID_WORK_DIR`를 사용한다.

기본 `--auth-source subscription`은 caller의 기존 subscription login만 사용하며 API key로
fallback하지 않는다. API-key billing을 의도적으로 승인한 경우에만
`--auth-source environment`를 명시해 opt-in한다. Claude OAuth는 두 120초 runtime
phase, 두 30초 begin/finalize deadline과 30초 scheduling cushion을 합친 behavioral
330초 validity margin을 요구하고 child environment에만 전달한다. Codex auth는
sealed memfd에 보관하고 bubblewrap 내 private writable tmpfs
`CODEX_HOME/auth.json`을 초기화해 atomic refresh를 허용하며, hooks overlay는
read-only로 유지한다. Environment-mode API key는 bubblewrap `--setenv`를 포함한 argv에
넣지 않고 runtime별 최소 child environment로만 상속한다. 따라서 host filesystem이나
process argv에 credential copy를 만들지 않는다.

SIGTERM이나 SIGKILL로 probe가 비정상 종료되면 credential이 없는 임시
repository/config residue는 남을 수 있다. Provider network는 Claude와 Codex별로
분리하지 않고 connectivity를 공유한다. 따라서 GitHub sinkhole/fake executable
경계 밖의 일반 egress 차단이나 provider connectivity 보장은 이 harness의 계약이 아니다.

```bash
rtk python3 scripts/probe-pre-pr-tribunal.py --runtime claude --repo-source "$PWD"
rtk python3 scripts/probe-pre-pr-tribunal.py --runtime codex --repo-source "$PWD"
rtk python3 scripts/probe-pre-pr-tribunal.py --runtime claude --auth-source environment --repo-source "$PWD"
```

uninstall 또는 수동 복구 시 전체 `settings.json`, `hooks.json`, `hooks.PreToolUse`,
`hooks.UserPromptSubmit`을 삭제하지 않는다. Claude에서는 matcher가 `Bash`이고 command가
installed `pre_pr_tribunal/claude_hook.py`인 group만, Codex에서는 command가 installed
`pre_pr_tribunal/codex_hook.py`인 matcherless group만 제거한다. 양쪽 runtime에서 command가
installed `pre_pr_tribunal/prompt_hook.py`인 UserPromptSubmit group도 각각 제거한다. 이어서
두 runtime의 `skills/pre-pr-tribunal` link와
`$HOME/.local/share/claude-config/pre_pr_tribunal/` package만 대상으로 한다. 다른 hook group과 Skill은
보존하며, repository의 `.review/`는 해당 review를 명시적으로 폐기할 때만 별도로 제거한다.

## 검증 명령 위생 가드

2026-09-01 도입 전 `~/.claude/projects/*/*.jsonl` 1,345개를 원문 노출 없이
raw 문자열로 집계했다. Bash 호출 35,585건 중 `|| echo`는 1,841건이었고, 넓은 후보
(`→|뿐|없음`)는 726건이었다. 이 중 651건(89.7%)은 `→`나 `뿐` 없이
`없음`만 포함해 `(없음)`, `파일 없음`, `출력 없음` 같은 상태 표기가 대부분이었다.
반면 `→` 또는 `뿐`이 fallback에 들어간 경우는 75건(고유 명령 68건)이었다.

구현 후 같은 날 live corpus를 셸 인식 파서로 재생한 시점에는 `|| echo` 후보가
1,852건으로 늘어 있었고, 실제 경고 대상은 55건(고유 명령 48건)이었다. raw 수치와
파서 수치의 차이는 따옴표·주석·heredoc 본문·후속 명령·리다이렉션에 있는 문자를
실제 `echo` 출력으로 세지 않기 때문이다.

따라서 이 훅은 `없음`을 포괄 차단하지 않는다. 따옴표 밖의 실제 셸 `||` 바로 뒤
`echo`가 출력할 문구에 `→` 또는 `뿐`이 있을 때만 reminder를 주입한다. 검색 인자나
문서 문자열 안의 `|| echo "…→…"`, 단순 부재 표기, `(no match)`는 통과한다.
permission deny는 하지 않으며 모든 경로에서 exit 0이다.

중첩 command/process substitution의 닫힘 경계는 `/bin/bash --noprofile --norc -n`의
parse-only 결과로 확인한다. 한 hook 호출 전체에서 parse 시도는 최대 64회·총 0.5초,
개별 시도는 최대 0.2초로 제한한다. process substitution 경계는 명령당 한 번만
계산해 모든 fallback 검사에서 재사용하며, Bash를 사용할 수 없거나 공유 예산 안에
구문 확인이 끝나지 않으면 명령을 실행하지 않고 fail-open한다.

킬스위치: `CLAUDE_SKIP_VERIFICATION_COMMAND_HYGIENE=1`.

## 디버그 로깅

훅이 실제로 언제 어떤 payload를 받는지 관찰하려면 두 방법 중 하나로 활성화:

```bash
# 방법 1: 환경변수
export CLAUDE_HOOK_DEBUG=1

# 방법 2: flag 파일 (현재 쉘 세션 제약 없음)
touch ~/.claude/logs/hook-debug.on
```

로그: `~/.claude/logs/hook-debug.log` (JSON Lines 형식)

예시 항목:
```json
{"ts": "2026-04-17T15:32:30", "tag": "notion", "payload_keys": ["session_id", "user_prompt"], "prompt_len": 2}
{"ts": "2026-04-17T15:32:30", "tag": "bg-task", "payload_keys": ["session_id", "tool_input", "tool_name"], "tool_name": "Bash"}
```

끌 때:
```bash
rm ~/.claude/logs/hook-debug.on   # 또는 unset CLAUDE_HOOK_DEBUG
```

로깅은 기본 OFF. 활성화 시 overhead는 무시 가능 (append 한 줄).

## 백그라운드 작업 카운터

`install.sh`는 `env.OMC_SKIP_HOOKS`가 없을 때만 `pre-tool-use,post-tool-use,context-guard-stop`으로 설정한다. 이 값은 oh-my-claudecode의 리마인더만 끄는 것이 아니라 pre-tool-use·post-tool-use 훅 전체를 끈다: persistent-mode Stop 훅이 의존하는 skill-active-state 기록, ultragoal deny 검사, `<remember>` 태그 저장이 함께 꺼진다. `context-guard-stop`은 컨텍스트 75% 이상에서 세션당 두 번 멈춤을 막고 `/compact`를 요구하는 Stop 훅이며, 끄면 `OMC_CONTENT_RULES=1`일 때 하는 최종 문구 검사도 꺼진다. 되돌리려면 `settings.json`의 `env`에 `"OMC_SKIP_HOOKS": ""`를 둔다. 빈 값은 어떤 OMC 훅도 끄지 않고, 키가 있으므로 재설치가 덮어쓰지 않는다(키를 지우면 다음 설치가 기본값을 다시 넣는다).

`bg-task-progress-hook.py`는 statusLine이 `🔄 BG:N` 표시를 할 수 있도록 세션별 파일을 관리한다.

| 경로 | 내용 |
|------|------|
| `~/.claude/state/bg-tasks/` | 루트 디렉토리 (권한 `0700`) |
| `~/.claude/state/bg-tasks/<session_id>/` | 세션별 서브디렉토리 |
| `~/.claude/state/bg-tasks/<session_id>/<tool_use_id>.task` | tool_use_id가 있을 때 Pre/Post 정확 매칭용 |
| `~/.claude/state/bg-tasks/<session_id>/<uuid>.task` | tool_use_id 없을 때 fallback |

- Pre (시작) 시: 파일 생성 → 카운터 증가
- Post (완료) 시: 같은 tool_use_id 파일 삭제 → 카운터 감소
- 자동 정리: 24시간 초과 파일은 statusLine 갱신 시 삭제
- 4시간 초과 파일은 카운트에서 제외 (orphan 방지)

## Escape Prefix 정리

사용자가 "이 메시지 한 번만" 훅 주입 없이 처리하고 싶을 때:

```
#noreminder 지금 중간 확인 받아줘
#nr OK
#raw 전체 저장
#silent 1,2
#조용히 예
```

영향 범위: UserPromptSubmit 훅 2개(notion, general). `carl-hook`은 별도 도구라 영향 안 받음.
`bg-task-progress-hook`은 사용자 prompt와 무관하게 도구 호출 파라미터를 검사하므로 escape 대상 아님.

## 추가/수정 시 체크리스트

- [ ] 훅 스크립트 최상위는 `try/except Exception`으로 감싸고 `return 0` 보장
- [ ] payload 키 이름은 snake_case와 camelCase 둘 다 fallback 처리
- [ ] Escape prefix 검사 먼저 수행 (UserPromptSubmit 훅의 경우)
- [ ] stdout 출력은 `<system-reminder>...</system-reminder>` 블록 형식
- [ ] 새 훅 추가 시 이 README의 표에 엔트리 추가
- [ ] `settings.json` 등록 시 필요하면 `matcher` 필드로 대상 도구 제한

## 실패 시 영향도 정리

| 훅 | 실패 원인 | Claude Code에 미치는 영향 |
|----|----------|---------------------------|
| carl-hook.py | CARL 파싱 오류 | CARL 규칙 주입 안 됨, 외 동작 정상 |
| notion-continuous | JSON 파싱 실패 | reminder 주입 안 됨 (조용히 스킵) |
| general-continuation | 정규식 오류 | 동일 — 조용히 스킵 |
| bg-task-progress | payload 키 불일치 | 카운터 증감/알림 누락, 도구 실행 자체는 정상 |
| delegate-nudge | transcript 파싱/상태 기록 실패 | 넛지 미주입 (조용히 스킵), 본 동작 정상 |
| verification-command-hygiene | payload/셸 토큰 파싱 실패 | 검증 명령 위생 경고 누락, Bash 실행 자체는 정상 |

**모든 훅은 exit 0을 반환**하도록 설계되어 Claude Code의 UserPromptSubmit / PreToolUse / PostToolUse 흐름을 중단시키지 않는다.
