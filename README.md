# claude-config

개인 Claude Code 설정 동기화 (스킬 + 커맨드 + 셸 함수 + 스크립트 + 글로벌 지침). 여러 호스트에서 공유.

## 포함

| 경로 | 내용 |
|---|---|
| `skills/plugin-toggle/` | 플러그인 on/off 스킬. `enabledPlugins` 토글 + **`/reload-plugins`로 재시작 없이 즉시 적용** |
| `skills/gstack-toggle/` | gstack 사용자 스킬(~47개) on/off 토글(디렉토리 이동 방식). 미설치 호스트선 no-op이라 안전 |
| `skills/artifact-publish/` | `artifact-outbox.py`로 내보낸 문서를 대화형 Claude Code 세션에서 claude.ai Artifact로 발행·재확인하고 outbox 항목에 기록하는 스킬 |
| `skills/deep-effort/` | 부른 요청이 끝날 때까지 작업 강도를 `xhigh`로 올리는 Claude Code 스킬. 전역 지침의 모델·작업 강도 선택에서 "깊게"를 고르면 Claude가 부름. 방식은 환경 변수 `EFFORT_CHOICE`로 고른다: 없거나 `fixed`면 지금 강도 그대로, `ask`면 어려운 작업에서 물어봄, `auto`면 묻지 않고 올림. 세션 하나에만 쓰려면 `EFFORT_CHOICE=ask claude --effort medium` 또는 `EFFORT_CHOICE=auto claude --effort medium`으로 시작한다(기본 강도가 `xhigh` 이상이면 올릴 것이 없어 두 방식 모두 작동하지 않음) |
| `slack-bridge/` | Slack 비공개 채널 ↔ Claude Code 세션 헤드리스 브릿지. `setup-slack-bridge.sh`로 systemd `--user` 서비스 설치. 상세는 `slack-bridge/README.md` |
| `shell/plug.sh` | `plug on\|off <key>` 셸 함수 (bkit/docs/pw/pyright/compound) |
| `scripts/` | 개인 hook/toggle과 **jhw-control-host.py** secure launcher: stop-text-required.py, timestamp-hook.py, bg-hud-complete.py, context-bar.sh, apex-toggle.sh, setup-mcp.sh, artifact-outbox.py |
| `hooks/` | 커스텀 훅 6개: carl·notion-continuous·general-continuation·post-info·post-action·bg-task. install.sh가 env-aware **자동 배선**(notion-continuous·post-info·bg-task는 소음으로 배선하지 않음, 스크립트 파일만 유지) |
| `commands/` | session-handoff 사용자 커맨드: `/handoff [세션명]`, `/resume [세션명]` |
| `manifest/` | `mcp.json` — MCP 서버 정의(공개 4 + 사내 4). `setup-mcp.sh`가 사용 |
| `claude-md/` | 글로벌 지침: **global-guidance.md**(공통·항상) + CLAUDE-notion.md(notion 환경) + RTK.md(rtk 환경) |

## 설치 (다른 호스트)

```bash
git clone https://github.com/jhw7500/claude-config.git
cd claude-config && ./install.sh
source ~/.bashrc
```

- `skills/`·`hooks/`·`commands/`·일반 `scripts/`는 **심볼릭 링크**라 `git pull`로 갱신됩니다. `commands/`는 `handoff.md`·`resume.md`만 배포하며 기존 동명 파일은 교체 전에 백업합니다. host-control
  launcher는 mode `0500` 보안 사본이므로 launcher만 갱신할 때는 `./install.sh --launcher-only`를
  사용합니다. 이 경로는 launcher의 보안 경로 검사와 atomic 설치만 수행하며 스킬·훅·설정·Task
  nudge·pre-PR tribunal 배포는 변경하지 않습니다.
- **Backlog drain (Claude/Codex)**: 이미 승인된 단일 Task Claim을 durable checkpoint로 진행하는 공통 Skill이다. 전체 설치는 양쪽 runtime의 `skills/backlog-drain`과 `scripts/backlog-checkpoint.py`를 같은 저장소 소스에 연결한다. helper는 명시 argv와 JSON 파일 또는 stdin만 받고 `next_action`이나 임의 shell을 실행하지 않는다. 설치 검증은 임시 HOME에서 수행하며 `--launcher-only`에는 이 자산이 포함되지 않는다.
- **Windows Terminal에서 빌드 서버 파일 열기**는 [호스트 매핑 설정과 클릭 검증 절차](docs/windows-file-links.md)를 참고한다.
- **Windows PC 확인 (`win-ps`)**: `~/.claude/scripts/win-ps`가 SSH 별칭 `winpc`의 PC에서 PowerShell 스크립트를 실행한다. 별칭과 비밀번호 없는 키는 `~/.ssh/config`에 직접 준비하고 실제 주소는 저장소에 넣지 않는다. 사용법과 세션이 지킬 안전 규칙은 [windows-pc.md](claude-md/guidance/windows-pc.md)에 있다. 이 규칙은 지침이며 명령을 막는 장치는 아니다. 실제 PC로 하는 시험은 `WIN_PS_LIVE=1 python3 -m pytest tests/test_win_ps.py`로 실행한다.
- **CLAUDE.md 전역지침 (env-aware)**: `~/.claude/CLAUDE.md`의 `claude-config:START/END` 블록만 관리 — 항상 `@global-guidance.md`, **notion MCP 있으면** `@CLAUDE-notion.md`, **`rtk` 있으면** `@RTK.md`를 자동 추가. **OMC 블록은 미변경**(inline/file-split 무관), 실행 전 `.bak` 백업
- **훅 자동 배선**: `settings.json`에 멱등 추가 — `.bak` 백업, `statusLine`·기존 훅 보존
  - **항상**: `timestamp`(프롬프트/완료) · `stop-text-required`(조기종료 방지·한국어 최종 답변 검사) · `general-continuation`
  - **notion 환경**: `post-action-tool-report`
  - **배선 해제(소음)**: `bg-task-progress` · `post-info-tool-continuation` · `notion-continuous-exec` — 신규 배선하지 않고, 재실행 시 `settings.json`에서 명령이 정확히 일치하는 기존 항목을 제거(스크립트 파일은 유지). `env.OMC_SKIP_HOOKS`는 키가 없을 때만 `pre-tool-use,post-tool-use,context-guard-stop`으로 설정(사용자 값은 보존). 이 값은 리마인더뿐 아니라 oh-my-claudecode의 pre-tool-use·post-tool-use 훅 전체를 꺼서 persistent-mode Stop 훅이 의존하는 skill-active-state 기록, ultragoal deny 검사, `<remember>` 태그 저장도 함께 꺼지고, 컨텍스트 75% 이상에서 `/compact`를 요구하는 Stop 훅 `context-guard-stop`도 꺼진다. 되돌리려면 `settings.json`의 `env`에 `"OMC_SKIP_HOOKS": ""`를 둔다. 빈 값은 어떤 OMC 훅도 끄지 않고, 키가 있으므로 재설치가 덮어쓰지 않는다(키를 지우면 다음 설치가 기본값을 다시 넣는다)
  - `carl-hook`은 파일만 동기화하고 자동 배선하지 않음(APEX/CARL 사용 시 수동 배선)
- **한국어 최종 답변 검사 (Claude Code Stop)**: 기존 `stop-text-required.py`의 같은 링크·Stop 명령으로 배포됩니다.
  코드 블록·인라인 코드·URL·경로와 명확한 `snake_case`·`camelCase`·여러 단어의 kebab 식별자,
  CLI 옵션을 제외한 한글·영문 글자가 80자 이상이고 한글 비율이 10% 미만이면 exit 2로
  한국어 재작성을 요청합니다. 평문 명령은 알려진 실행 파일로 시작하고 옵션·경로 등 명령
  구문이 있는 줄만 제외합니다. 목록 안의 들여쓴 설명은 본문에 포함합니다.
  짧은 답변·코드뿐인 답변은 언어 검사에서 통과하고, 빈 결과 보고는 기존 검사가 담당합니다.
  공식 `last_assistant_message`가 있으면 이를 사용하며, 없는 파일 기반 입력은 최대
  8회·0.1초 간격으로 다시 읽습니다. `stop_hook_active=true`에서는 다시 차단하지 않으며
  SubagentStop·Codex에는 언어 검사를 적용하지 않습니다.
  재읽기 중 확인한 최종 답변 판정은 이후 일시적인 읽기 실패에도 유지합니다.
  종료 면제는 `이제 종료`·`exit`·`quit` 같은 짧은 전체 발화에만 적용하므로,
  `끝까지 작업해줘`·`exit code를 확인해줘` 같은 일반 요청은 검사를 우회하지 않습니다.
  - 영어 답변이 필요한 세션은 `CLAUDE_STOP_KOREAN=0 claude`로 시작합니다. 이 환경변수는 한국어 검사만 끄며 기존 빈 결과 보고 검사는 유지합니다. 기본 임계값은 오탐을 줄이도록 보수적으로 정했습니다. 새 호스트는 `./install.sh`로 설치하고, 기존 링크가 다른 runtime checkout을 가리키는 호스트는 해당 checkout을 갱신해야 반영됩니다.
- **Task nudge (Claude/Codex)**: `task_nudge.py`와 Claude/Codex adapter는 심볼릭 링크가 아닌 owner-only 중립 사본으로 설치된다. source update 뒤에는 `./install.sh`를 다시 실행한다. Claude `settings.json`과 Codex `~/.codex/hooks.json`은 기존 항목을 보존하는 additive merge이며, 활성 전역 AGENTS의 `claude-config:task-nudge:START/END` marker 밖 내용도 보존한다.
  - 설치기는 portfolio 조회나 자격증명 접근을 실행하지 않는다. 새 설치 또는 파일 hash가 바뀐 뒤에는 Codex에서 `/hooks`를 열어 변경 hash를 직접 검토한 뒤 trust한다; installer는 trust를 자동 승인하지 않는다.
- **Change Evidence 안내 (Claude/Codex)**: 커밋 생성 또는 PR 본문 생성·갱신을 준비할 때만 [Contract v1 정본](https://github.com/jhw7500/automation/blob/0d97a63891ba4473a3a189eae643f8059b76eb56/docs/change-evidence-contract-v1.md)과 JHW 작성 스킬을 참조한다. Claude는 `global-guidance.md`, Codex는 별도 `claude-config:change-evidence:START/END` AGENTS 블록으로 같은 조건을 받는다. 이 안내 자체는 새 훅이 아니며 task-nudge의 Task 선택이나 pre-PR Tribunal의 PR 생성 게이트를 변경하지 않는다. 커밋 형식 위반은 별도의 커밋 시점 게이트 훅(`scripts/install-commit-gate.py`가 `~/.local/share/claude-config/commit_gate/`에 설치)이 막는다.
  - 배포 순서: 먼저 `jhw-notion`의 guarded 설치·활성화 절차로 Claude `/jhw:commit`·`/jhw:pr`와 Codex `$jhw-commit`·`$jhw-pr`가 실제 설치됐는지 확인한다. 그다음 `claude-config`를 갱신하고 `./install.sh`를 다시 실행한다. Claude 지침 `~/.claude/global-guidance.md`는 심볼릭 링크가 아닌 복사본이고 Codex AGENTS 블록도 설치기가 기록하므로, 저장소 갱신만으로는 어느 쪽도 바뀌지 않는다. 두 지침은 새 세션에서 확인한다. 작성 스킬이 없는 호스트에서는 배포 누락을 알리고 계약 준수를 주장하지 않는다.
  - `install.sh`는 Claude 지침을 먼저 복사한 뒤 task-nudge 설치기로 Codex AGENTS 블록을 기록한다. 설치기가 실패하면(관리 마커 중첩·누락 포함) Claude 지침만 갱신된 채 중단될 수 있으므로 양쪽 활성화가 동기화됐다고 간주하지 말고, 오류를 고친 뒤 재실행하여 두 지침을 확인한다.
  - 현재 `jhw-notion` PR 작성 절차의 생성 명령은 pre-PR Tribunal 게이트의 canonical command가 아니다. `--repo`뿐 아니라 동적 `--base`와 변수 인자도 게이트가 거부하므로 `--repo`만 빼서 재시도하지 않는다. `$jhw-pr`/`/jhw:pr`는 본문 작성·검증 단계까지만 따르고, 검증을 통과한 본문 파일을 canonical command에 넘겨 PR을 별도 생성한다. 두 흐름을 그대로 이어 실행하거나 gate를 우회하지 않는다.
  - 설치기는 change-evidence 블록을 제거하지 않으며, 이전 버전의 설치기를 다시 실행해도 이 블록은 남는다. 반대로 이 설치기가 남아 있는 동안에는 블록을 손으로 지워도 다음 `./install.sh` 실행이 블록을 다시 추가한다. 따라서 철회는 `global-guidance.md`의 해당 절과 설치기의 Codex 블록 기록을 함께 되돌린 버전으로 `./install.sh`를 다시 실행한 뒤, 각 호스트의 활성 AGENTS 파일에서 `claude-config:change-evidence:START/END` 블록을 직접 지우는 순서로 한다.
  - 커밋 시점 게이트(`install.sh`가 설치)는 jhw7500 저장소의 커밋 메시지가 Change Evidence 형식을 어기면 막고, 사용자 승인 뒤 커밋 한 건만 통과시킨다. automation validator·규칙의 바이트 동일 사본을 `hooks/commit_gate/vendor/`에 두고 `SOURCE.json`으로 고정해 실행한다. 다른 git 명령은 막지 않고 Tribunal도 호출하지 않는다. 정본 v1 좌표가 바뀌면 양쪽 지침의 링크를 명시적으로 갱신하고 `tests/task_nudge/test_change_evidence_guidance.py`를 실행한다. 이미 스킬을 적용한 작업은 반복 호출하지 않는다.
  - 알려진 한계: `rtk git …`·`rtk proxy git …`는 `git …`과 똑같이 판정한다. 그 밖의 `rtk` 형태(`rtk` 옵션, 다른 명령)는 해석하지 않고 경고만 한 채 통과한다.
  - Codex CLI 0.177.0에서 `exec_command`의 작업 디렉터리를 생략하거나 절대경로로 지정해 보니, 두 경우 모두 PreToolUse 이벤트의 `tool_name`은 `Bash`였다. `tool_input.workdir` 키는 없었고 최상위 `cwd`가 실제 실행 디렉터리와 일치했다. 게이트는 키가 없으면 `cwd`를, 키에 절대경로가 있으면 그 경로를 사용한다. 키가 있지만 값이 유효한 절대경로가 아니면 커밋 명령에 경고를 남기고 통과시킨다. [실측 기록 #277](https://github.com/jhw7500/claude-config/issues/277#issuecomment-7611672871)
  - CI는 로컬 훅 실행 여부와 별개로 PR의 커밋 범위와 기본 브랜치 push 범위에서 비머지 커밋의 메시지를 감사한다. 위반은 보고용이며 머지를 차단하지 않는다. [감사 워크플로](.github/workflows/commit-evidence-audit.yml)
- **GitHub PR 리뷰 요청 (Claude/Codex)** — 새 PR과 기존 PR의 추가 커밋에 리뷰를 요청할 때 `@codex review` 댓글을 기본으로 포함한다. 설치된 JHW PR 스킬이 현재 head/base로 요청을 묶고 같은 요청을 재사용한다. `--no-review`를 우선하며, `--app-reviewers`로 App 발송 대상을 지정한다(`none`이면 App 요청 생략). `--reviewers`는 대기 대상을 고른다. 지정 리뷰어만 요청할 때 공유 리뷰 라벨이 다른 워크플로우를 실행한다면 해당 리뷰어의 개별 요청 경로를 사용한다. `./install.sh`가 Claude 전역 지침과 Codex의 `claude-config:pr-review` AGENTS 블록을 갱신한다.
- **Artifact outbox (Codex → Claude)**: Artifact 발행은 `/login`한 대화형 Claude Code 세션에서만 된다. 그래서 Codex는 확정 문서를 `~/.claude/scripts/artifact-outbox.py export`로 저장소 밖 outbox에 내보내고, Claude Code의 `artifact-publish` 스킬이 발행·재확인·기록을 맡는다. Codex 안내는 별도 `claude-config:artifact-outbox:START/END` AGENTS 블록으로 설치기가 기록한다. 스크립트 링크와 블록 모두 `./install.sh`를 다시 실행해야 반영된다.
- `context-bar`(statusLine 교체)는 **미포함** (현재 OMC HUD와 상호배타라 별도 결정 필요)

## pre-PR tribunal

`./install.sh`는 Claude/Codex 공용 tribunal package와 Skill을 owner-only 대상으로 설치하고,
Claude `settings.json`에는 `Bash` matcher를, Codex `hooks.json`에는 matcher 없는
`PreToolUse` group을 기존 hook을 보존하며 추가한다. 설치 뒤 Codex에서는 `/hooks`를 열어 새 hook
hash와 command를 직접 검토하고 trust해야 한다. installer는 trust를 대신 승인하지 않는다.

PR을 만들기 전 Claude에서는 `/pre-pr-tribunal`, Codex에서는 `$pre-pr-tribunal`을 실행한다.
review 상태는 현재 저장소의 ignored `.review/`에만 남고 HOME이나 다른 checkout과 공유되지 않는다.
각 round는 독립 Reviewer A/B/C report로 finalize하며, blocker가 계속되면 최대 3 round에서 멈춰
사용자 개입을 요청한다. 현재 snapshot에 결합된 pass verdict가 있을 때만 direct
`PATH=/usr/bin:/bin /usr/bin/gh pr create --base <verdict-base>` shell command가 통과한다. Base는 literal로 명시해야
하며 verdict는 symbolic branch 이름까지 저장한다. Repo/head override, 선행·후행 command,
command substitution, redirection, shell expansion, 동적 shell/env 또는 Git target 환경을 섞은
형태는 `COMMAND_AMBIGUOUS`로 차단된다. 이 검사는 PR 생성이 글자로 보이는 명령에만 적용한다. 대소문자와
관계없이 단어 `gh`가 있거나, 따옴표, 역슬래시, 줄 이음(줄 끝 역슬래시와 줄바꿈)을 빼고 나머지 줄바꿈을 공백으로 읽었을 때 단어 `pr` 바로 다음에,
또는 바로 이어 온 옵션·리디렉션·확장(`$`, 백틱)·중괄호에서 200자 안에 단어 `create`나 `new`가 있는 명령이다. `pr-body.md new`처럼 다른 단어가 끼면 세지 않는다. `right`나 `GH_TOKEN`처럼 다른 단어 속의 `gh`는 세지 않는다. 따옴표, 역슬래시,
줄 이음으로 쪼갠 `gh`와, 역슬래시, `$`, `-` 바로 뒤에서 시작해 `gh`로 끝나는 단어(`-Sgh`)는 센다. 그 밖의 명령은 통과한다. GNU `env -S`의 option cluster/long-option 축약과
split operand 뒤 argv, shell `-c` 앞의 operand option, `pr`과 `create` 사이의 `gh` global
option도 같은 candidate 경계에서 검사한다. 실행 위치의 정적 quote/escape 제거 이름은 실제
argv 이름으로 인식하며, GNU split-string의 `\c` 종료 문법, official `gh pr new` alias와
Bash `coproc` candidate도 안전하게 fail closed한다. GitHub CLI가 system/global/local/worktree
scope에서 읽는 effective default는 없거나 origin을 가리키는 exact marker 하나만 허용한다.
Pass 경로는 exact command-local `PATH=/usr/bin:/bin`과 literal `/usr/bin/gh`를 함께 요구한다.
이 PATH 바인딩은 유일한 선행 assignment여야 한다. 바인딩 누락·중복·변형, Bash `+=`, 추가
`HOME`/config assignment, bare/다른 executable 경로, control/process wrapper 또는 `LD_*`
loader override는 `COMMAND_AMBIGUOUS`로 차단된다. 인식 범위에는 Bash `builtin command`/
`builtin exec`와 `chrt`, `ionice`, `nice`, `nohup`, `setsid`, `stdbuf`, `sudo`, `taskset`,
`timeout` 실행 래퍼가 포함된다.
상속된 `GIT_EDITOR=true`를 허용한다. 상속된 `GIT_NO_REPLACE_OBJECTS=1`은 `refs/replace/`가
없는 저장소에서 허용한다. 대체 참조가 함께 있으면 심사 diff 레시피와 PR 실행의 Git 객체 해석이
달라질 수 있어 `REPOSITORY_UNSUPPORTED`로 차단한다. 두 변수의 다른 값과 command-local
할당은 계속 차단한다. Bounded scanner reason은
`[PRE-PR-TRIBUNAL:COMMAND_AMBIGUOUS:<REASON>]`에 포함되지만 명령 원문과 환경 값은
반사하지 않는다.

이 gate는 실수를 막기 위한 것이며 Claude/Codex shell hook에 보이는 direct `gh pr create`만 다룬다.
`bash < file`처럼 실행할 내용이 명령에 보이지 않거나 이름을 변수로 숨긴 형태는 막지 않는다. GitHub UI에서의 PR
생성, `gh api`, shell alias/function, 또는 다른 간접 API 호출은 gate 대상이 아니므로 별도 운영 통제가
필요하다. 1 MiB를 넘는 hook payload는 command를 신뢰할 수 없으므로 bounded deny한다.

자동 통과는 현재 snapshot에 결합된 PASS 또는 policy-off SKIPPED verdict에만 적용된다. Finalized
round-3 FAIL이나 INCONCLUSIVE에서는 Skill이 bound head, diff, round, status와 blocker count를 보여
준 뒤 사용자의 명시적 승인을 받아 표시한 verdict digest와 exact snapshot/verdict/runtime에 결합된 one-shot grant를 기록할 수
있다. 심사 전에 장비 항목을 승인받은 INCONCLUSIVE에서는 `skills/pre-pr-tribunal/references/round.md`의 조건이
모두 맞을 때 그 답이 이 승인이며, grant 하나에만 쓴다. Hook은 이 grant를 canonical PR command
실행 전에 원자적으로 소비하므로 GitHub CLI 실패 후 재시도에도 새 승인이 필요하다. Early-round,
incomplete, stale, unsafe, invalid 또는 ambiguous 상태는 이 승인으로 우회할 수 없다.
설치·복구와 검증 절차는 [hook 운영 문서](hooks/README.md#pre-pr-tribunal-운영)를 따른다.

실제 runtime canary는 `/usr/bin/bwrap` 안에서 GitHub hostname을 sinkhole하고 발견된
모든 fixed `gh` 경로를 exact fake executable로 덮는다. Runtime stdout/stderr는
`/dev/null`로 폐기하며 missing phase의 `D/0`, pass phase의 `A/1` marker만 schema-v2
report로 판정한다. Claude OAuth는 child environment에만 전달하고 Codex auth는 sealed
memfd에서 tmpfs `CODEX_HOME/auth.json`으로만 초기화하므로 host filesystem에 credential
copy를 만들지 않는다. Environment-mode API key도 bubblewrap argv가 아닌 최소 child
environment로만 전달한다. 이 경계를 준비할 수 없으면 fail closed한다.

## 토글 메커니즘 — 2종류 (대체 불가, 병행)

| 대상 | 메커니즘 | 도구 |
|---|---|---|
| **마켓플레이스 플러그인** (bkit, document-skills 등) | `enabledPlugins` 부울 토글 + `/reload-plugins` | `plug` / plugin-toggle 스킬 |
| **스킬 묶음** (gstack ~47) | 스킬 디렉토리를 `~/.claude/skills-disabled/`로 **이동** (gstack 본체·CLI 보존) | gstack-toggle 스킬 |
| **커맨드 프레임워크** (APEX 7) | `commands/` 그룹을 `~/.claude/_disabled/commands/`로 **이동** | `apex-toggle.sh` |

→ 둘 다 플러그인이 아니라 디렉토리 이동 방식이라 plugin-toggle로 대체되지 않습니다. 각자 전용 토글을 씁니다.

## 사용

```bash
plug off bkit                            # 플러그인 끄기 → 세션에서 /reload-plugins
# gstack 스킬셋은 Claude 세션에서 "gstack 켜줘/꺼줘" (gstack-toggle 스킬)
~/.claude/scripts/apex-toggle.sh off     # APEX 커맨드 비활성화 → 새 세션
```

### Claude/Codex 위임 계측

```bash
python3 scripts/delegation-ratio.py --days 14 --json                 # 기존 Claude 계측
python3 scripts/delegation-ratio.py --source codex --days 14 --json  # 별도 Codex 계측
python3 scripts/codex-delegation-ratio.py --overall --json            # Codex 전용 진입점
```

기본 입력은 Claude의 `~/.claude/projects`이며 기존 출력과 실험 기준은 유지됩니다.
`--source codex`는 `~/.codex/sessions`의 독립 집계기로 연결합니다. 두 집계기 모두
`--root`, `--days`, `--since YYYY-MM-DD`, `--overall`, `--json`을 지원합니다.

Codex 결과는 `descriptive_only: true`인 서술 지표입니다. 첫 `session_meta`와 fork의
own-history 경계로 메인/자식을 나누고, `response_item`의 도구 호출·출력을 집계합니다.
부모 복사본과 `event_msg`의 UI 복사본은 새 실행으로 세지 않습니다. 외부 `history_base`
prefix는 따라 읽지 않으며, 경계를 확인할 수 없는 fork는 보류합니다.
복사된 main fork는 `forked_from_ordinal_exclusive`, 자식 투영은
`subagent_history_start_ordinal`을 사용합니다. 두 경계를 합치거나 `history_base`와
같아야 한다고 가정하지 않습니다. 구버전의 누락된 `session_id`는 `id`로 읽고,
외부 parent 필드가 없거나 null이면 중첩된 spawn parent를 허용합니다. 명시된 root ID가
잘못됐거나 외부·중첩 parent가 서로 다르면 해당 파일을 보류합니다.

Codex `delegation_pct`는 메인의 spawn/followup 요청 수를 **전체 관측 main 도구 호출 수**로
나눈 값입니다. `functions.exec` 같은 배치 wrapper는 `opaque_calls`로 표시하고 분모에
포함합니다. 자식 호출은 `sub_tool_calls`, 출력은 `main_bytes`/`sub_bytes`로 분리합니다.
출력 크기는 저장된 output JSON 값의 UTF-8 직렬화 바이트이며, 잘림 전 실행 결과 전체나
토큰 수가 아닙니다. `offload_pct`도 이 저장된 출력 바이트의 자식 비중입니다.

`coverage`는 보류·깨진/미지원 기록·충돌·고아 출력과 약한 ID의 수를 드러냅니다.
`coverage.main_threads`/`sub_threads`는 중복·역할 충돌을 제외한 유효한 thread ID 수로,
빈 thread와 날짜 범위 밖의 thread도 포함합니다. `overall.sessions`/`subagent_sessions`는
선택한 기간 안에 집계된 호출·출력이 있는 thread 수입니다.
`complete: false` 결과를 전체 계측으로 해석하지 마세요. 누락된 root는 실패하며, 빈 root의
0 결과와 구분합니다. Codex 비율은 기존 Claude 비율과 분모가 달라 직접 비교하거나 합산하지
않고, 사전등록한 delegate-nudge 성공/롤백 판정에도 넣지 않습니다.

Claude의 codex-companion Bash 호출은 이번 변경에서 별도 위임 태그로 재분류하지 않습니다.
명령 문자열만으로 실제 위임과 인용·실패를 구분하거나 두 로그를 공통 실행 ID로 연결할
근거가 없어, Bash의 기존 분류를 보존하고 Codex 기록 자체를 별도로 관찰합니다.

## Project Control Task launcher

<!-- jhw-control-host-v7-operator-contract:start -->
`jhw-control-host`는 clean shell에서 Project Control 호출에 필요한 non-secret 좌표와 세 credential을
parent shell에 남기지 않고 child `jhw-control`에만 주입하는 **secure-store-only** launcher입니다.
contract v7은 아래 18개 command family만 공개합니다. lifecycle mutation은 hidden preflight 뒤에만
실행하고, 읽기 전용 진단은 preflight 장애 중에도 secure launcher 경계 안에서 실행합니다. Board
command는 credential provider와 hidden preflight를 거치지 않는 별도 config-only 경계를 사용합니다.

### v7 contract inventory

<!-- jhw-control-host-v7-contract:start -->
| Inventory | Exact v7 values |
| --- | --- |
| launcher command families | `unlock`, `preflight`, `portfolio status`, `task start`, `task child-start`, `task contract`, `task completion-ready`, `task promote`, `task status`, `task handoff`, `task finish`, `task recover`, `task assert-owner`, `board status`, `board acquire`, `board with`, `repository register`, `project register` |
| hidden preflight mutations | `task start`, `task child-start`, `task contract`, `task completion-ready`, `task promote`, `task finish`, `task recover --action force-end|takeover|cleanup`, `repository register`, `project register` |
| read-only without hidden preflight | `task status`, `task handoff`, `task assert-owner`, `task recover --action status`, `board status` |
| credential-free board execution | `board status`, `board acquire`, `board with` |
| compatibility projections | `task start`, `task finish`, `task child-start` |
| generic Task results | canonical JSON object pass-through after common security validation |
| downstream errors | code `[A-Z][A-Z0-9_]{1,63}`, optional reason `[a-z][a-z0-9_]{0,63}`, exit `1|2|4|75|78` |
<!-- jhw-control-host-v7-contract:end -->

`--contract`의 exact v7 출력은 다음 한 줄 JSON입니다. 필드나 command family가 빠지거나 추가된
출력은 v7 계약이 아닙니다.

```json
{"commands":["unlock","preflight","portfolio status","task start","task child-start","task contract","task completion-ready","task promote","task status","task handoff","task finish","task recover","task assert-owner","board status","board acquire","board with","repository register","project register"],"credential_policy":"secure-store-only","name":"jhw-control-host","version":7}
```

지원 범위는 Linux Secret Service(DBus session), `/usr/bin/python3`의 system `keyring`·`SecretStorage`,
그리고 `auth status --show-token --json hosts`와 secure credential store를 지원하는 GitHub CLI입니다.
launcher는 현재 UID의 private `/run/user/<uid>`와 실제 D-Bus UNIX socket을 직접 검증·파생하므로
Codex/Claude parent shell에 `XDG_RUNTIME_DIR`나 `DBUS_SESSION_BUS_ADDRESS`를 주입하지 않습니다.
store가 잠겨 있으면 사용자 터미널에서 다음 한 명령으로 먼저 풉니다.

```bash
jhw-control-host unlock
```

이 명령은 기존 `org.freedesktop.secrets` owner를 고정하고 GNOME keyring 40의 exact private
`UnlockWithMasterPassword` 계약을 feature-detect한 뒤 canonical login collection만 해제합니다.
daemon을 생성·교체하거나 collection을 생성하지 않으며, 암호는 echo 없이 읽어 child 메모리와 로컬
D-Bus에만 전달하고 argv·환경·파일·출력에는 넣지 않습니다. 모든 종료 경로에서 terminal 상태를
복구하고 읽지 않은 입력도 폐기합니다. 비지원 Secret Service나 계약 변경은
fail-closed합니다. 이미 풀렸으면 암호를 묻지 않습니다. 잠금 해제 후 backend를 고정해 다음 값을
명시적으로 provision합니다.

Board command를 제외한 credential-dependent command는 provider 실행 전후에 `NO_AUTO_START` probe를 수행합니다.
두 probe는 canonical user bus의 single Secret Service owner, GNOME private interface, login collection의
unlocked 상태를 credential 없이 확인합니다. provider 구간에서 owner가 교체되면
`OS_CREDENTIAL_STORE_CHANGED`로 실패하고 downstream control child를 실행하지 않습니다. process 수는
authority가 아니며 launcher는 daemon을 start/restart/kill하지 않습니다.

`board status`, `board acquire`, `board with`는 board registry와 host-local lock state에만 접근하므로
Secret Service, GitHub CLI, Project token, Repository token, Notion credential을 조회하거나 child에
전달하지 않습니다. `board status`와 `board acquire`는 bounded canonical JSON만 반환합니다. `board with`는
lease를 잡은 뒤 실행하는 operator command의 stdio를 그대로 연결하고 종료 코드와 termination signal을
보존합니다.

`repository register`는 고정 순서의 `--repo-id`, `--slug`, `--repo-path`와 optional exact
`--allow-public true`만 받습니다. launcher는 hidden preflight를 통과한 뒤 요청을 trusted
`jhw-control`에 전달하고, 성공 출력의 `repo_id`, `slug`, `allow_public`을 요청 좌표에 묶어 검증한 뒤
`created`와 함께 네 필드만 반환합니다. checkout root·단일 origin fetch/push URL 검증, ordinary Git
child의 credential 제거, Registry 생성·재등록 상태 전이는 `jhw-control`의 경계이며 launcher가
중복 구현하거나 영속 결과를 추론하지 않습니다. launcher 출력에는 checkout path를 반환하지 않습니다.

`project register`는 `--project`, `--title`, `--objective`, `--repo-id`, `--status`, `--priority`,
`--health`, `--next-action`, `--last-reviewed` 아홉 flag를 모두 요구합니다. flag 순서는 자유이며
`--repo-id`만 1개 이상 64개 이하로 반복할 수 있고 중복은 거부합니다. launcher는 형식과 bounded
값을 검증하고 hidden preflight를 통과한 뒤 같은 argv를 trusted `jhw-control`에 전달합니다. 제목,
목표, 다음 작업, 저장소 ID는 `portfolio status` 한 페이지에 JSON과 Markdown으로 두 번 실립니다. 두 번
실린 크기가 4096 bytes를 넘으면 등록한 뒤 조회 전체가 실패할 수 있어 등록 전에 거부합니다. 성공
출력은 요청과 일치하는 `project_id`, 공개 가능한 `project_item_id`, `source_node_id` 세 필드만
반환합니다. 요청과 다른 Project ID, 누락·추가 응답 필드, credential이나 보호 경로가 섞인 출력은
전체를 거부합니다.

```bash
/usr/bin/python3 -I -m keyring --keyring-backend keyring.backends.SecretService.Keyring set jhw-control GH_PROJECT_TOKEN
/usr/bin/python3 -I -m keyring --keyring-backend keyring.backends.SecretService.Keyring set jhw-control NOTION_API_KEY
gh auth login --hostname github.com --git-protocol ssh --web
```

Project token과 Repo token은 달라야 합니다. GitHub CLI 저장 상태는 `gh auth status --hostname github.com
--active --json hosts`의 단일 active entry가 `tokenSource=keyring`이어야 하며, 평문 `hosts.yml` token은
거부됩니다. 계정이 없거나 평문 저장 상태이면 위 `gh auth login`을 다시 수행하고 launcher로
`tokenSource=keyring`을 재검증합니다(credential store가 없어서 `gh`가 평문 fallback하면 계속 거부).
`install.sh`는 launcher를 전용 `0700` 디렉터리의 mode `0500` 사본으로 atomic 설치하고
`~/.local/bin`에는 그 사본의 링크만 배치합니다. **설치 중 credential 조회·갱신을 하지 않고** 기존
파일 값을 자동 migration하지 않습니다. 잠김 시 조치는 `jhw-control-host unlock` 하나이며,
runtime 누락·credential 누락 시에도 launcher가 출력하는 path-free 단일 조치만 수행합니다.

보안 경계에서 현재 UID는 OS credential store에 접근할 수 있는 신뢰 주체입니다. launcher는 그 밖의
로컬 principal이 바꿀 수 있는 executable 및 ancestor를 거부합니다. group-write는 해당 group의
primary/supplementary member가 현재 UID 하나뿐임을 계정 DB에서 확인할 때만 허용하고, POSIX
access/default ACL과 world-write는 거부하며, ambient
`PATH`·Python/Node preload·credential 환경은 상속하지 않습니다. 고정 PATH의 모든 검색 디렉터리도
credential 조회 전에 같은 기준으로 검사하고, 검색 디렉터리 자체에는 sticky world-write도 허용하지
않습니다. installer 역시 `$HOME`부터 launcher entrypoint/target까지 기존 원본·해결 경로 체인을 먼저
검사합니다. 따라서 downstream `jhw-control` 설치물과 그 상위 디렉터리도 다른 principal의 write
권한이 없어야 합니다.

```bash
"$HOME/.local/bin/jhw-control-host" --contract
"$HOME/.local/bin/jhw-control-host" unlock
"$HOME/.local/bin/jhw-control-host" preflight
"$HOME/.local/bin/jhw-control-host" portfolio status
"$HOME/.local/bin/jhw-control-host" task start --resolve-from-checkout true <registration-args>
"$HOME/.local/bin/jhw-control-host" task child-start <child-args>
"$HOME/.local/bin/jhw-control-host" task contract <contract-args>
"$HOME/.local/bin/jhw-control-host" task completion-ready <evidence-args>
"$HOME/.local/bin/jhw-control-host" task promote <promotion-args>
"$HOME/.local/bin/jhw-control-host" task status --task <tsk-id>
"$HOME/.local/bin/jhw-control-host" task handoff --task <tsk-id>
"$HOME/.local/bin/jhw-control-host" task finish --task <tsk-id> --claim <clm-id> --status <completed|handoff|abandoned>
"$HOME/.local/bin/jhw-control-host" task recover --task <tsk-id> --expect <clm-id> --action <status|force-end|takeover|cleanup>
"$HOME/.local/bin/jhw-control-host" task assert-owner --task <tsk-id> --claim <clm-id>
"$HOME/.local/bin/jhw-control-host" board status [<board-id>]
"$HOME/.local/bin/jhw-control-host" board acquire <board-id> <acquire-args>
"$HOME/.local/bin/jhw-control-host" board with <board-id> <lease-args> -- <command> [args...]
"$HOME/.local/bin/jhw-control-host" repository register --repo-id <repo-id> --slug <owner/name> --repo-path <absolute-checkout-root> [--allow-public true]
"$HOME/.local/bin/jhw-control-host" project register --project <prj-id> --title <title> --objective <objective> --repo-id <repo-id> [--repo-id <repo-id> ...] --status <proposed|active|paused|completed|cancelled> --priority <P0|P1|P2|P3> --health <on-track|at-risk|blocked|unknown> --next-action <task:tsk-id-or-wait:condition> --last-reviewed <YYYY-MM-DD>
```

재부팅 뒤에는 canonical owner가 준비된 후 interactive terminal에서 unlock을 한 번 허용합니다. 이어서
ambient D-Bus 좌표가 없는 clean environment에서 contract와 preflight를 검증합니다.

```bash
env -i HOME="$HOME" LANG=C.UTF-8 PATH=/usr/local/bin:/usr/bin:/bin \
  "$HOME/.local/bin/jhw-control-host" --contract
env -i HOME="$HOME" LANG=C.UTF-8 PATH=/usr/local/bin:/usr/bin:/bin \
  "$HOME/.local/bin/jhw-control-host" preflight
```

새 tmux session에서도 같은 clean preflight가 성공해야 하며 pane이 상속한 `XDG_RUNTIME_DIR` 또는
`DBUS_SESSION_BUS_ADDRESS`에 의존하면 안 됩니다. 실패 시 per-pane `dbus-run-session`, 추가 daemon,
plaintext 또는 encrypted-file backend로 fallback하지 않습니다. systemd user session과 canonical owner를
복구하고 unlock과 두 preflight를 반복합니다. 상세 절차와 오류별 복구·migration·rollback 경계는
[Secret Service 운영 절차](docs/security/jhw-control-host-secret-service-operations.md)를 따릅니다.

`task start`와 `task finish`는 v3 public projection과 caller-coordinate binding을 유지하고 안전한
additive downstream field는 무시합니다. `task child-start`는 `task_id`, `claim_id`, `branch`,
`worktree_ref` 네 좌표만 반환합니다. 나머지 Task command의 result object는 common envelope와
sensitive scan을 통과한 뒤 canonical JSON으로 다시 직렬화합니다. command별 상세 result schema는
`jhw-control` 한 곳에서 관리합니다.

downstream error는 stable code, optional bounded reason, 원래 exit를 보존합니다. host는 command별
code allowlist나 code-to-exit 표를 복제하지 않습니다. workflow 분기에 필요한 `conflicting_claim`은
`task_id`, `claim_id`, `host`, `branch`, `worktree_ref`, `started_at` 여섯 coordinate만 남깁니다.
`retained_claim`, `retained_task`도 각 canonical coordinate만 남기고 그 밖의 detail은 폐기합니다.
`COMMAND_FAILED`의 bounded `command`, `exit_code`, optional `stderr_head`는 진단을 위해 보존하고,
Board 충돌은 bounded `conflicting_board`의 `board_id`와 holder 또는 reservation coordinate만 남깁니다.

`board with`의 streaming operator output을 제외한 모든 child output은 최대 12 KiB, duplicate-free 단일 JSON, success stdout/error stderr, success command
binding을 만족해야 합니다. credential과 protected config/store/state/checkout path가 raw 또는 encoded
형태로 섞이면 `SENSITIVE_OUTPUT_REJECTED`로 전체 출력을 폐기합니다. raw `jhw-control task`, ambient
credential, 파일 credential fallback은 제공하지 않습니다.

설치기는 exact v5·v6 계약과 위 exact v7 계약을 함께 수용해야 합니다. 각 버전에서 command family가
하나라도 빠지거나 임의 command가 추가된 계약, 버전과 command 목록이 어긋난 계약은 거부합니다.
설치기 구현에서 v5 commands는 위 v7 목록의 앞 16개, v6 commands는 앞 17개, v7 commands는 18개
전체입니다. 세 버전 모두 `credential_policy`는 `secure-store-only`, `name`은 `jhw-control-host`이며
그 밖의 최상위 필드는 허용하지 않습니다. 설치기 격리 테스트는 exact v5·v6·v7 세 입력을 각각
수용하고, 각 버전의 필수 command 삭제, 임의 command 추가, version과 commands 교차 조합,
최상위 필드 추가를 각각 거부해야 합니다.
배포 순서는 `jhw-notion 설치기 v5·v6·v7 호환 배포 → claude-config launcher v7 배포 → clean-shell
--contract/preflight → 별도 승인 후 실제 Project 등록`입니다. 운영
배포와 실제 Project 등록은 각각 별도 승인 단계입니다.
#68 stability gate는 `canonical owner 확인 → 필요 시 1회 interactive unlock → clean contract/preflight
→ tmux clean preflight → 실제 Project 등록` 순서로 위 rollout 사이에 적용합니다. credential migration은
없으며 rollback도 이전 검증 launcher의 atomic 재설치와 같은 unlock/preflight 검증만 수행합니다.
<!-- jhw-control-host-v7-operator-contract:end -->

## MCP 등록 (opt-in)

MCP 서버는 호스트별 상태(설치·키·경로)라 `install.sh` 본체에 넣지 않고 **별도 스크립트**로 둡니다.
필요한 호스트에서만:

```bash
bash scripts/setup-mcp.sh --no-internal     # preview/check (사내 포함은 옵션 생략)
bash scripts/setup-mcp.sh --no-internal --apply
# 이전 스크립트가 만든 legacy local 항목까지 user scope로 명시적으로 이동할 때만:
bash scripts/setup-mcp.sh --no-internal --apply --migrate-local
```

기본 실행과 `--check`는 비파괴 preview이며 `--dry-run`은 호환 별칭입니다. 종료 코드는
동기화 완료 `0`, missing/drift `2`, 안전하게 진행할 수 없는 상태 또는 운영 오류 `1`,
잘못된 모드 조합 `64`입니다. 변경은 `--apply`를 명시한 경우에만 수행합니다.

`manifest/mcp.json`의 서버는 개인 프로젝트 전반에서 쓰는 `user` scope로 관리합니다.
기존 type/command/args/env를 비교해 `IN_SYNC`, `MISSING`, `DRIFT`만 값 없이 보고합니다.
현재 작업 프로젝트의 project scope에 같은 이름이 있으면 항상 `SHADOWED`로 차단합니다.
legacy local 항목도 기본적으로
차단하며, 검토 후 `--apply --migrate-local`을 명시한 경우에만 모든 local project map에서
해당 관리 이름을 제거하고 user 항목으로 이동합니다. 관리하지 않는 항목과 다른 설정 키는 보존합니다.

apply는 `claude` 자식 프로세스나 remove/add 명령을 실행하지 않습니다. private regular file인
사용자 설정을 잠근 뒤 preview 때 읽은 전체 바이트와 다시 비교합니다. 설정 디렉터리도 현재 사용자
소유의 실제 directory이며 group/world-writable이 아니어야 합니다. preview의 directory inode를
apply에서 다시 확인하고, lock/read/temp/replace/fsync를 같은 dirfd에 고정합니다. 모든 관리 항목을
mode `0600` 임시 파일에 만든 후 한 번의 atomic replace로 커밋하며, 비교 중 외부 변경이 감지되면
아무것도 적용하지 않고 중단합니다. 이 스크립트의 동시 실행은 lock으로 직렬화되지만 lock을 따르지 않는
외부 설정 변경과 함께 실행해서는 안 됩니다. project `.mcp.json`도 preview에서 전체 바이트를 snapshot하고
커밋 직전에 다시 비교하므로 동시에 변경되면 적용 없이 중단합니다. replace 후 directory fsync만 실패하면
이미 적용됐을 수 있으므로 `APPLIED_UNCONFIRMED`를 보고하며, 다른 설정 작업을 멈춘 뒤 `--check`로 실제
상태를 확인합니다.

placeholder는 Claude Code가 MCP를 시작할 때 확장하므로, 새 Claude 세션을 시작하는 프로세스에
host-control/credential store가 필요한 변수를 주입해야 합니다. `setup-mcp.sh`는 저장소의
`secrets.local.env`를 읽거나 export하지 않으며, manifest의 env에는 기본값 없는 `${VAR}`만
저장합니다. command에는 placeholder를 허용하지 않고, args에는 manifest가 승인한 정확한 경로
표현 `${FILESYSTEM_MCP_ROOT}`, `${JHW_NOTION_DIST}/index.js`만 허용합니다. credential
플래그·label, URL userinfo, credential-bearing 연결 URL/URI/DSN, capability URL과 현재
credential 환경값의 복제를 preflight에서 거부합니다. percent-encode나 JSON string escape로
감싼 carrier도 정규화해 검사합니다. Oracle의 target 없는 `user/password`는 정확한
`sqlplus`/`sql`/`sqlcl` 실행 문맥과 `--connect`/`--logon` 값 문맥에서만 차단해 일반
`owner/repository` 경로와 구분합니다. `curl`, MySQL/MariaDB, Redis, Mongo shell,
`sshpass`, `sqlcmd`/`osql`/`bcp`, Docker/Podman login의 credential-bearing 단축 옵션도 해당
명령 문맥에서만 판정하며, `sh` 계열의 `-c`, `env`/`sudo`, `timeout`/`nohup`/`nice`/`stdbuf`가
감싼 하위 명령까지 같은 검사를 재귀 적용합니다.
이 검사는 임의의 모든 CLI가 가진 비밀번호 문법을 추측하는 범용 secret detector가 아닙니다.
일반 구조 carrier, 현재 환경의 credential 값, 위에 열거한 명령 문맥을 보호 범위로 삼습니다.
manifest에 새 command나 새로운 args 형식을 추가할 때는 literal 차단 사례와 정상 대조군을
보안 회귀 테스트에 함께 추가해야 합니다. 현재 관리 manifest의 실제 값은 env placeholder로만
전달되며 설정 payload, argv, 출력에 들어가지 않습니다.

`secrets.local.env`는 아래 Slack 브릿지 전용입니다. Slack setup만 이 파일이 현재 사용자 소유
regular file, mode `0600`, hard-link 1개인지 검증하고 data-only assignment로 파싱합니다.
기존 파일에 MCP 항목이 남아 있으면 제거하고 credential store/host-control 환경으로 옮겨야 하며,
Slack 이외의 변수 이름은 setup 단계에서 거부됩니다.

공개 4개(brave/pdf/sequentialthinking/filesystem) + 사내 4개(cts-email/cts-ta/jhw-notion/ssh-mcp).
notion(OAuth)은 수동 확인이 필요합니다.
credential 노출 대응은 [MCP credential 운영 절차](docs/security/mcp-credential-incident-response.md)를 따릅니다.

## 동기화하지 않는 것 (중요)

- `~/.claude/settings.json`, `~/.claude.json` 은 호스트마다 설치 플러그인·MCP·프로젝트 경로가 달라
  통째 동기화하면 다른 호스트가 깨집니다. 플러그인 정책은 각 호스트에서 `plug`/스킬로 적용하세요.

## 배경

무거운 플러그인(bkit always-on ~13k tok 등)을 전역 off baseline으로 두고, 필요할 때만 켜서
plan 사용 한도 소비와 응답 stall을 줄이기 위한 설정입니다.

## Slack 브릿지

폰/Slack에서 기존 Claude Code 세션을 이어서 작업. (독립 서비스)

1. `manifest/slack-app.yaml` 로 Slack 앱 생성 → 토큰 3개 + 내 user ID 확보
2. `secrets.local.env` 에 `SLACK_BOT_TOKEN/SLACK_APP_TOKEN/SLACK_CHANNEL_ID/SLACK_ALLOWED_USER_ID`
3. `bash scripts/setup-slack-bridge.sh`  (systemd `--user` 서비스 등록·기동)

상세·명령어·한계는 `slack-bridge/README.md` 참조.
