# #297 PR 생성 게이트의 셸 문맥 설계

2026-12-15 · 기준 커밋 `eef9c4a`

PR 생성 후보를 찾는 두 경로가 같은 셸 구문을 다르게 읽으면,
한 경로에서 검사한 실행 영역을 다른 경로가 데이터로 넘길 수 있다.
#297 본문의 경계 문제 두 부류, 힌트 경로의 heredoc 문제, #294에서 옮긴 16개 사례를
공통 판정 기준으로 다룬다. 16개 사례는 후속 댓글이 확장한 범위를 따른다.
[#297 본문](https://github.com/jhw7500/claude-config/issues/297),
[heredoc 후속 사례](https://github.com/jhw7500/claude-config/issues/297#issuecomment-7697998906),
[이관된 16개 사례](https://github.com/jhw7500/claude-config/issues/297#issuecomment-7699531164)

## 기준 커밋의 판정 경로

1. `_Parser._parse_group`은 일반 단어를 읽은 뒤 괄호 문맥의 `case`를 거부한다.
   `_parse_redirection`은 피연산자와 heredoc 구분자를 별도로 읽는다.
   `_parse_heredoc_body`는 본문을 큰따옴표와 유사한 확장 문맥으로 읽고,
   `_scan_parsed_context`가 발견한 중첩 실행을 검사한다.
   [정규 파서](https://github.com/jhw7500/claude-config/blob/eef9c4a6af322e6ced248514854f63b93f555e9e/hooks/pre_pr_tribunal/shell_scan.py#L405),
   [리다이렉션 읽기](https://github.com/jhw7500/claude-config/blob/eef9c4a6af322e6ced248514854f63b93f555e9e/hooks/pre_pr_tribunal/shell_scan.py#L814),
   [본문 및 중첩 검사](https://github.com/jhw7500/claude-config/blob/eef9c4a6af322e6ced248514854f63b93f555e9e/hooks/pre_pr_tribunal/shell_scan.py#L910)
2. 일부 파싱 실패나 크기 제한 초과 시 `_has_unquoted_candidate_hint`가
   `_StreamingHint`를 사용한다. `_finish_word`에서 리다이렉션 피연산자를 처리하는
   분기가 `case` 검사보다 먼저 끝난다. heredoc 힌트는 첫 치환 이후 본문을 일반
   명령처럼 다시 읽는다. 이때 본문 문맥이 사라진다는 문제가 #297 댓글에 기록됐다.
   [실패 분기](https://github.com/jhw7500/claude-config/blob/eef9c4a6af322e6ced248514854f63b93f555e9e/hooks/pre_pr_tribunal/shell_scan.py#L302),
   [힌트 단어 처리](https://github.com/jhw7500/claude-config/blob/eef9c4a6af322e6ced248514854f63b93f555e9e/hooks/pre_pr_tribunal/shell_scan.py#L3070),
   [힌트 본문 처리](https://github.com/jhw7500/claude-config/blob/eef9c4a6af322e6ced248514854f63b93f555e9e/hooks/pre_pr_tribunal/shell_scan.py#L3490)
3. `scan_pr_create`는 현재 스캐너와 고정된 `shell_scan_floor.py`의 결과를 합친다.
   두 판정이 모두 돌아온 경우 일치하는 `NO_MATCH`와 `PR_CREATE`만 유지하고,
   불일치나 불확실한 후보를 거부한다. 스캐너 한쪽의 예외에는 다른 쪽 결과를 사용한다.
   최초 탐지까지 예외가 전파되면 현재 게이트는 `NOT_PR_CREATE`를 반환한다.
   게이트는 후보 탐지 뒤 승인 증거의 base를 넣어 다시 검사한다. `UNSAFE_PR_CONTEXT`의 제한된 `cd` 재검사도 이 계약에 포함된다.
   [floor 합성](https://github.com/jhw7500/claude-config/blob/eef9c4a6af322e6ced248514854f63b93f555e9e/hooks/pre_pr_tribunal/shell_scan.py#L269),
   [base 결합](https://github.com/jhw7500/claude-config/blob/eef9c4a6af322e6ced248514854f63b93f555e9e/hooks/pre_pr_tribunal/gate.py#L256),
   [게이트 진입점](https://github.com/jhw7500/claude-config/blob/eef9c4a6af322e6ced248514854f63b93f555e9e/hooks/pre_pr_tribunal/gate.py#L363)

## 구문과 문맥별 판정

`Data`는 해당 구간이 데이터를 전달한다는 판정이다. 입력 전체를 `NO_MATCH`로
판정하려면 관련 실행 영역의 검사도 끝나야 한다. `Scan`은 그 영역을 검사한다는 뜻이다.
경계나 실행 여부가 확인되지 않으면 `Deny`를 적용한다. 직접 후보는 대상과 승인
증거를 검증하는 기존 게이트를 통과해야 한다.

| Syntax | Context | Main scanner | Limit or hint path |
| --- | --- | --- | --- |
| Direct PR creation | One supported top-level command | Existing gate checks | Deny if not fully parsed |
| Unquoted literal `case` | Command word or argument inside an ancestor closed by `)` | Deny | Deny, including overflow |
| Unquoted literal `case` | Redirect operand, here-string word or heredoc delimiter in the same group | Deny before consuming the operand | Deny before skipping the operand |
| Quoted or escaped `case` | Proven data word, including a redirect operand | Data, scan embedded expansion | Same if the role is proven |
| Top-level `case` | No ancestor with an uncertain group boundary | Keep prior command and data handling | Keep prior handling if fully inspected |
| Command or process substitution | Word, redirect operand or group | Scan each child in its own context | Scan each child, deny on lost context |
| Legacy backquote substitution | Command, quoted word or arithmetic context | Resolve the outer boundary before scanning the child | Apply the same boundary rule |
| Here-string or pipe | Data consumer or interpreter input | Scan expansions and classify the consumer | Deny if interpreter input is unresolved |
| Quoted heredoc delimiter | Body supplied to a data consumer | Data with no shell expansion | Data after delimiter and consumer checks |
| Unquoted heredoc delimiter | Body that Bash expands before redirecting | Scan every active substitution | Scan every active substitution in body context |
| Heredoc in compound input | Delimiter, pending body or group boundary is uncertain | Deny | Deny |
| Dynamic expansion | Command or launcher argument affects execution | Scan, deny on unresolved executable | Same with bounded inspection |
| Arithmetic expansion | Nested command-bearing expansion | Scan, deny on unknown boundaries | Preserve nested command context or deny |
| Shell function | Command or interpreter resolution can change | Deny on unresolved resolution | Deny on unresolved resolution |
| File descriptor | Connected input may be interpreted as code | Resolve consumer and input source, or deny | Same with bounded inspection |
| Execution environment | Startup, command resolution or input can change | Deny on unresolved execution state | Deny on unresolved execution state |

`case`는 역할을 소비하기 전에 검사할 대상으로 둔다. GNU 문서는 예약어 인식을
인용 여부와 구문 위치에 연결한다. #297은 Bash가 리다이렉션 근처에서 경계를 다르게
읽는 사례를 기록했다. 따라서 스캐너가 붙인 피연산자 역할만으로 괄호 안의
인용되지 않은 `case`를 안전하다고 판단할 수 없다. 그룹 밖 `case`, 인용된
단어, 정상적인 리다이렉션은 기존 대조 동작을 기준으로 삼는다. 괄호 안에서
일반 파일 이름으로 `case`를 쓰는 명령도 새 규칙에 걸릴 수 있으므로 차단 변화를
말뭉치에서 확인한다.
[GNU Bash 예약어](https://www.gnu.org/software/bash/manual/bash.pdf#page=15),
[#297의 경계 기록](https://github.com/jhw7500/claude-config/issues/297)

백틱 치환은 외부 경계를 먼저 확정해야 한다. Bash의 백틱 이스케이프 규칙을
적용할 때는 내부 명령의 인용 상태보다 외부 종료자 검사를 먼저 한다.
외부 경계를 확정한 뒤 내부 명령의 따옴표와 단어 역할을 해석한다. 두 계층의
경계가 확정되지 않으면 거부한다. 일반 백틱 치환은 경계를 확정한 뒤 기존 기준으로 검사한다.
[GNU Bash 명령 치환](https://www.gnu.org/software/bash/manual/bash.pdf#page=42)

heredoc은 구분자 인용과 본문 입력 소비자를 함께 기록한다. 인용된 구분자는
셸의 본문 확장을 막는다. 인용되지 않은 본문에서는 일반 작은따옴표와 주석처럼
보이는 텍스트가 본문 데이터다. 이 문자들 앞뒤의 활성 치환을 모두 검사한다.
셸이나 `source`가 입력을
코드로 읽을 수 있는 경우에는 별도로 입력 흐름을 확인한다. 보류된 구분자나
치환을 끝까지 확인할 수 없으면 불확실한 입력으로 거부한다.
[GNU Bash heredoc](https://www.gnu.org/software/bash/manual/bash.pdf#page=50),
[힌트 경로 보고](https://github.com/jhw7500/claude-config/issues/297#issuecomment-7697998906)

인용되지 않은 매개변수·명령 치환·산술 확장 결과는 단어 분할을 거칠 수 있다.
인용되지 않은 경로 패턴은 파일 목록으로 바뀔 수 있고, 인용된 위치 매개변수나
배열도 목록 형태로 확장될 수 있다. 정규 검사는 인자 수가 확정되지 않은 단어가
여러 실행 역할을 맡을 수 있다고 본다. 힌트 검사도 같은 문맥에서 차단한다.
명령 앞 셸 대입과 리다이렉션 피연산자는 해당 구문 역할에서 검사하며, 치환
내부의 명령은 별도로 검사한다.
[GNU Bash 단어 분할](https://www.gnu.org/software/bash/manual/bash.pdf#page=44),
[경로명 확장](https://www.gnu.org/software/bash/manual/bash.pdf#page=45),
[위치 매개변수](https://www.gnu.org/software/bash/manual/bash.pdf#page=30)

### 이관된 16개 사례의 적용 문맥

행 번호는 이관 댓글 표의 사례 순서다. 각 행은 회귀 검증에서 확인할 실행 문맥을
가리킨다.

| Comment row | Family | Context to decide |
| ---: | --- | --- |
| 1 | Word splitting | Parameter expansion and field separators in word formation |
| 2 | Word splitting | Variable expansion and field separators at command selection |
| 3 | Arithmetic substitution | Active command substitution in an arithmetic expression |
| 4 | Arithmetic substitution | Active command substitution in an array subscript |
| 5 | Function and command resolution | Function definition and command name from parameter expansion |
| 6 | Function and command resolution | Function definition and dynamically produced command words |
| 7 | Function and command resolution | Function definition, variable command name and fallback |
| 8 | Shell input | Here-string feeding an interpreter whose name is dynamic |
| 9 | Shell input | Output of a data-producing command piped to a shell |
| 10 | Shell input | Here-string and a wrapper that changes interpreter resolution |
| 11 | Shell input | Shell option and an explicit descriptor-backed script operand |
| 12 | Shell input | Sourced input from a descriptor-backed operand |
| 13 | Shell input | Pipeline source and consumer after command normalization |
| 14 | Execution environment | Prompt expansion under shell startup options |
| 15 | Execution environment | Imported function and command resolution |
| 16 | Execution environment | Dynamic startup environment and descriptor-backed input |

셸 입력 분류는 파일 디스크립터, 명령 인자, 파이프의 실제 소비 경로에 연결한다.
환경과 입력이 함께 관여하는 16번은 두 문맥을 함께 판정한다. 위 판정은 구현 목표다.
[이관 댓글](https://github.com/jhw7500/claude-config/issues/297#issuecomment-7699531164)

## 구현 방향

문맥에 따라 적용되는 판정 규칙을 공통으로 둔다. 정규 파서는 단어와 중첩 노드를
기존 방식으로 만든다. 힌트는 제한된 상태만 유지하되 같은 규칙을 단어를 소비하거나
프레임을 닫기 전에 호출한다. 판정에 필요한 단어 역할과 경계가 공통화 범위다.
공통 규칙의 호출 지점과 판정 결과를 문맥별로 검증한다.

- `case` 규칙은 정규 파서의 일반 단어와 리다이렉션 단어, 힌트의 일반 단어와
  피연산자 분기에서 적용한다. 인용 상태, 단어 역할, 상위 그룹 경계를 보존한다.
  힌트에서 프레임 한도를 넘으면 경계를 잃은 상태를 명시한다.
- 백틱 경계 규칙은 일반 단어, 큰따옴표, 산술 안에서 치환을 열 때 적용한다.
  백틱 프레임을 읽는 중에는 외부 종료자를 내부 인용 상태보다 먼저 처리한다.
  heredoc 힌트는 구분자까지 본문을 읽는 동안 확장 문맥을 유지하고, 각 치환의
  실행 영역만 자식 문맥에서 검사한다.
- 이번 범위의 문맥 손실은 `UNMODELED_EXPANSION` 사유의 `AMBIGUOUS_CANDIDATE`로
  전달한다. 예산 고갈로 실행 영역을 끝까지 확인하지 못하면 해당 제한 사유로
  거부한다. `cd` 재검사는 기존 `UNSAFE_PR_CONTEXT`에서만 허용한다. 기존 거부 사유와
  우선순위에 따라 floor 고정본과 현재 스캐너의 판정을 합치고, 직접 후보의 base와 대상을 검증한다.
  크기, 토큰, 깊이, 대기 본문 한도도 검증 범위에 둔다.
- 실행 환경이나 입력 소비자를 정적으로 확인할 수 없는 이관 사례에는
  문맥을 알 수 없다는 판정을 사용한다. 엄밀한 판단에 Bash 옵션이나 세션 상태가
  필요한 곳도 같은 기준을 적용한다. 예외를 좁히려면 해당 문맥의 판정 근거를 갖춘다.

## 검증 기준

1. 쉘 실행이 없는 구문 검사에서 정규 경로와 제한에 따른 힌트 경로를 각각 확인한다.
   각 문맥의 판정은 base 미지정, base 지정, 게이트 진입점에 걸쳐 대조한다.
   분류 단위에서는 불필요한 실행문 없이 역할, 인용 상태, 중첩 구조를 검사할 수 있다.
2. 제한의 바로 아래와 경계, 초과 입력 및 큐 포화에서 검사 완결 여부를 확인한다.
   여러 활성 치환 사이에 일반 작은따옴표나 주석처럼 보이는 본문이 있는 경우,
   인용 구분자, 탭 제거, 줄 연속, 그룹 경계에서 본문 해석과 순서를 확인한다.
   백틱에서는 내부 인용과 외부 종료자 판정 순서를 확인한다.
3. 그룹 밖 `case`, 인용된 `case`, 데이터 소비자의 heredoc, 일반 백틱 치환,
   기존의 정상적인 단일 입력을 대조군으로 사용한다. 기준 커밋과 바뀐 판정을 비교해
   새로 차단되는 정상 명령 수와 대표 문맥을 기록한다. 호스트에서 확인한 Bash는
   5.1.16이며, 배포 검증에서는 각 어댑터의 실제 Bash와 옵션을 확인한다.
4. 구문 수용 여부는 정책이나 실행 효과와 별개로 검증한다.
   `bash -n` 결과는 구문 점검에만 사용하고, 게이트의 허용 근거는 정적 판정과
   대상 결합 검사에서 얻는다.
   [GNU Bash 셸 처리 순서](https://www.gnu.org/software/bash/manual/bash.pdf#page=11),
   [GNU Bash의 `-n` 옵션](https://www.gnu.org/software/bash/manual/bash.pdf#page=81)

## 구현 검증

시작 환경의 trace prompt는 명령 위치의 대입과 환경 변경 명령에서 추적한다.
명령을 읽은 순서대로 환경을 갱신해 뒤에 나오는 중첩 문맥에 전달하고, 중첩
문맥이 끝나면 부모의 환경을 복원한다. heredoc 본문은 구분자를 읽은 시점의
파이프 입력과 환경을 상속한다. 힌트에서 `env`의 분할 문자열은 명령 끝에서
자체 인자와 뒤따르는 인자를 같은 환경과 상속 입력 안에서 검사한다.

셸에 전달되는 명령 문자열의 값을 확정할 수 없으면 정규 검사와 힌트 검사에서
차단한다. 치환을 수행하는 내부 명령을 검사해도 그 결과로 얻는 스크립트의 값은
확정되지 않는다. 고정된 ANSI-C 이스케이프만 사용한 리터럴은 디코딩한 내용을
검사한다. [GNU Bash ANSI-C 인용](https://www.gnu.org/software/bash/manual/bash.pdf?from=20423#page=13)

셸 옵션이나 옵션 값의 확장 때문에 인자 경계를 확정할 수 없으면 두 검사에서
차단한다. `--`로 옵션의 끝을 명시한 뒤의 파일 인자에는 기존 입력 및 경로 검사
규칙을 적용한다.

작업 디렉터리를 바꿀 수 있는 명령이나 실행 대상이 미확정인 명령 뒤에는 같은 셸에서
상대 스크립트와 시작 파일의 경로를 확정할 수 없다고 본다. Bash의 실행 모드에
따라 경로 형태의 이름도 셸 함수로 해석될 수 있다. 래퍼의 이름과 경로는 인자
해석에 사용하며, 부모 상태의 격리는 서브셸, 파이프라인 앞 단계, 백그라운드처럼
구문으로 확인되는 경우에 적용한다.
[GNU Bash POSIX 모드](https://www.gnu.org/software/bash/manual/html_node/Bash-POSIX-Mode.html)

래퍼에서 지정한 디렉터리는 해당 호출과 그 중첩 스크립트에 적용한다.
`env`의 분할 문자열을 인자로 풀어도 같은 규칙을 적용한다. 분할 후 실행 대상이
미확정이고 호출이 부모 셸에 영향을 줄 수 있으면 부모의 디렉터리도 불확실한 것으로
기록한다. 디렉터리 변경이 관찰되지 않은 일반 상대 경로와 절대 경로에는 기존
판정 기준을 적용한다.

구문·문맥 회귀 테스트는 정규 검사, 제한 시 힌트 검사, 공개 게이트의 결과를
대조한다. 이관된 다섯 부류의 16개 행은 구문 역할을 나타내는 무해한 입력으로
검사한다. 정적 분석으로 base 미지정과 base 지정 결과를 모두 확인한다.
[스캐너 회귀 테스트](../../../tests/pre_pr_tribunal/test_shell_scan.py)

## 1라운드 심사 보완

- `A-R1-001`은 정규 스캐너와 고정 스캐너의 내부 예외를 `SCAN_FAILURE`로 차단한다.
  각각의 내부 예외를 주입한 테스트에서 공개 게이트가 `COMMAND_AMBIGUOUS`를
  반환했다. 공개 스캐너 호출 자체의 예외를 처리하는 `gate.py` 분기는 후속 범위다.
  [공개 게이트](../../../hooks/pre_pr_tribunal/gate.py)
- `A-R1-002`는 토큰을 읽은 두 검사에서 환경 변경 명령의 인자를 공통으로 판정한다.
  옵션 종료 뒤에도 인자를 확인하며, 이름을 확정할 수 없으면 시작 파일과 trace prompt
  상태를 불확실한 것으로 기록한다. [GNU Bash 내장 명령](https://www.gnu.org/software/bash/manual/bash.pdf#page=58)
- `A-R1-003`은 명령 없는 `PS4` 대입을 이후 검사에 전달한다. 명령 앞 대입은
  해당 호출에 적용하고, 중첩 문맥을 닫을 때 부모 환경을 복원한다.
  [GNU Bash 단순 명령 확장](https://www.gnu.org/software/bash/manual/bash.pdf#page=51)

### `7b61e93` 심사 보완

- 셸 시작 환경의 `SHELLOPTS`에서 `xtrace`가 활성화됐거나 활성화 여부가
  불확실한 경우를 호출 문맥에 기록한다. 시작 시 추적 프롬프트의 평가를 배제할 수
  없는 셸 호출과 실행 대상이 불확실한 호출은 차단한다. 실행 래퍼의 환경 대입도
  호출 문맥에 포함한다. 별도 프로세스에서 실행되는 환경 변경 명령의 영향은
  그 프로세스에 한정한다. 옵션 종료와 분할 문자열은 동일한 인자 검사를 사용하며,
  분할 문자열을 단어 목록으로 확정할 수 없으면 `ENV_SPLIT_STRING`으로 차단한다.
  [GNU Bash 환경 변수](https://www.gnu.org/software/bash/manual/bash.pdf?from=20423#page=104),
  [GNU Bash 추적 옵션](https://www.gnu.org/software/bash/manual/bash.pdf?from=20423#page=83)
- 최초 스캔, `cd` 내부 스캔, base 지정 스캔에서 스캐너 예외를
  `COMMAND_AMBIGUOUS`와 `SCAN_FAILURE`로 보고한다. 스캐너가 직접 반환한
  `SCAN_FAILURE`도 동일한 차단 사유로 전달한다.
  [게이트 회귀 테스트](../../../tests/pre_pr_tribunal/test_gate_adapters.py)

### PR #301 호환성 검토

`*.md`, `notes-[ab].txt`처럼 확장자가 고정된 단순 파일명 패턴은 매칭된 인자마다
확장자를 보존한다. 정규 검사는 이 인자의 실행 이름과 하위 명령 역할을 제외하고,
인자 개수의 변화와 옵션 가능성은 계속 계산한다. 힌트 검사는 앞서 실행 후보를
찾지 않은 일반 인자 위치에서 같은 파일명 조건을 사용한다.
[GNU Bash 파일명 확장](https://www.gnu.org/software/bash/manual/bash.pdf#page=45)

디렉터리 변경 뒤 상대 경로 스크립트는 실행 파일을 가리키는 실제 경로를 확인할
수 없으므로 차단한다. 리터럴 절대 디렉터리로 이동하는 구문도 실행 시점의 현재
디렉터리를 증명하지 못한다. 일반 절대 스크립트 경로는 디렉터리 변경 이후에도
독립적으로 판정한다.

### 검증 재현

저장소 루트에서 아래 명령을 실행한다. 스캐너, 게이트·어댑터, 설치·스킬 계약
테스트를 각각 실행한다. 임시 홈 설치는 테스트 픽스처에서 수행한다.

```bash
python3 -B -m pytest -q --tb=no -p no:cacheprovider tests/pre_pr_tribunal/test_shell_scan.py
python3 -B -m pytest -q --tb=no -p no:cacheprovider tests/pre_pr_tribunal/test_gate_adapters.py tests/pre_pr_tribunal/test_gate_cd_prefix.py
python3 -B -m pytest -q --tb=no -p no:cacheprovider tests/pre_pr_tribunal/test_installer.py tests/pre_pr_tribunal/test_install_integration.py tests/pre_pr_tribunal/test_skill_contract.py
```

아래 비교 명령은 `eef9c4a`의 테스트 선언에서 기준 입력 87개를 골라 두 base
모드에서 174개 판정을 비교한다. 136개 판정은 기준과 일치하며, 19개 입력은
두 모드에서 차단된다. 옵션 종료를 확정할 수 없는 입력 4개와 실행 인자 수를
확정할 수 없는 입력 15개가 해당한다. 인자 수가 미확정인 입력은
`UNKNOWN_LAUNCHER` 13개, `UNSAFE_PR_CONTEXT` 1개, 힌트 경로의 `PARSE_ERROR`
1개다. 입력 문자열은 파이썬 스캐너의 데이터로만 사용한다.

```bash
python3 -B - <<'PY'
import ast
from collections import Counter
import re
import subprocess
import sys
import types

sys.path.insert(0, "hooks")
from pre_pr_tribunal import shell_scan

base = "eef9c4a6af322e6ced248514854f63b93f555e9e"

def read_baseline(path):
    return subprocess.check_output(["git", "show", f"{base}:{path}"], text=True)

names = {
    "test_braces_that_only_print_or_stay_literal_are_no_match",
    "test_data_command_words_that_cannot_form_pr_create_stay_no_match",
    "test_heredocs_read_within_one_group_stay_no_match",
    "test_ordinary_expansion_commands_stay_no_match",
    "test_ordinary_heredoc_bodies_stay_no_match",
    "test_parens_bash_pairs_the_same_way_stay_no_match",
    "test_round_1_scripts_and_unrelated_commands_stay_no_match",
    "test_shell_and_source_forms_without_gh_stay_no_match",
    "test_shells_with_a_script_stay_no_match",
}
commands = set()
for node in ast.parse(read_baseline("tests/pre_pr_tribunal/test_shell_scan.py")).body:
    if not isinstance(node, ast.FunctionDef) or node.name not in names:
        continue
    for decorator in node.decorator_list:
        if not isinstance(decorator, ast.Call) or len(decorator.args) < 2:
            continue
        key, cases = decorator.args[:2]
        if not isinstance(key, ast.Constant) or key.value != "command":
            continue
        if not isinstance(cases, (ast.List, ast.Tuple)):
            continue
        for item in cases.elts:
            if isinstance(item, ast.Call) and item.args:
                item = item.args[0]
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                if not re.search(r"\b(?:gh|curl|wget|ssh)\b", item.value, re.I):
                    commands.add(item.value)

assert len(commands) == 87, len(commands)
baseline = types.ModuleType("pre_pr_tribunal.compatibility_baseline")
baseline.__package__ = "pre_pr_tribunal"
sys.modules[baseline.__name__] = baseline
source = read_baseline("hooks/pre_pr_tribunal/shell_scan.py")
exec(compile(source, "baseline/shell_scan.py", "exec"), baseline.__dict__)
decisions = [
    (
        baseline.scan_pr_create(command, expected_base=expected_base),
        shell_scan.scan_pr_create(command, expected_base=expected_base),
    )
    for command in sorted(commands)
    for expected_base in (None, "master")
]
changes = [
    (old.kind.value, new.kind.value, new.reason)
    for old, new in decisions
    if old.kind.value != new.kind.value
]
assert Counter(changes) == {
    ("no_match", "ambiguous_candidate", "DYNAMIC_SHELL_SCRIPT"): 8,
    ("no_match", "ambiguous_candidate", "UNKNOWN_LAUNCHER"): 26,
    ("no_match", "ambiguous_candidate", "UNSAFE_PR_CONTEXT"): 2,
    ("no_match", "ambiguous_candidate", "PARSE_ERROR"): 2,
}, changes
print(f"{len(commands)} input strings, {len(decisions) - len(changes)} matching decisions,"
      f" {len(changes)} conservative refusals")
PY
```
