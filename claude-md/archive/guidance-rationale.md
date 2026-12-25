# 전역 지침 근거·이력 아카이브
`claude-md/global-guidance.md`는 매 세션 컨텍스트에 로드된다. 행동 규칙이 아닌 근거·이력·세부 참조 값은
토큰 비용을 줄이려고 이 파일로 원문 그대로 옮겼다(2026-10-20). 이 파일은 세션에 로드되지 않으며,
규칙 자체의 정본은 `global-guidance.md`와, 거기서 분리한 `claude-md/guidance/*.md`다.

## tribunal 심사 단위 축소 (전역) — 2번 항목의 근거

 근거는 커밋 히스토리에 있다 —
   `review-fix round` 커밋들의 메시지가 reviewer·라운드별 finding ID를 담고 있고
   (`git log --all --format=%B | grep -oE '[ABC]-R[0-9]+-[0-9]{3}' | sort -u`), 그중 여럿은
   결함을 **직전 라운드 수정에 명시적으로 귀속**한다(예: `b22788f` — "Reviewer B proved two
   defects in the round-1 fix"). 다만 모든 커밋이 귀속을 적지는 않으므로 **전체 비율은
   이 히스토리만으로 재계산되지 않는다** — 세려면 봉인된 리포트를 따로 모아야 한다.

## tribunal 심사 단위 축소 (전역) — 5번 항목 원문 (floor 값 목록·intensity 세부)

5. **floor는 내릴 수 없고, "문서"의 범위는 생각보다 훨씬 좁다.** 빌트인 risk floor는 저장소
   설정으로 **올릴 수만** 있다. floor **0은 `docs/`·`doc/` 아래의 `.md`·`.mdx`·`.rst`·`.txt` 뿐**이다.
   일반 소스·테스트 확장자가 50이고, **나머지는 전부 100**이다 — 민감 접두사(`hooks/`·`skills/`·
   `commands/`·`claude-md/`·`config/`·`manifest/`·`migrations/`·`auth/`·`deploy/`·`.github/workflows/`
   등)에 걸리면 `sensitive-path` 100, 어디에도 안 걸리면 fallback이 50이 아니라 **`unknown-path` 100**
   이다. 그래서 저장소 루트의 `README.md`·`CHANGELOG.md`도 100이고, `docs/` 아래여도 확장자가 문서
   계열이 아니면(`docs/x.png`) 100이다. `hooks/**`를 건드리는 변경은 항상 iterative 모드이므로
   그런 저장소일수록 1~3번이 중요하다. 다만 **iterative는 모드이지 리뷰어 수가 아니다** — 활성
   리뷰어는 설정이 정하고, 설정 파일이 없으면 기본값 A·B만 돈다(C는 기본 비활성). 몇 명이 도는지는
   `begin` 출력의 `active_reviewers`를 본다. **예측하지 말고 설치본으로 직접 실행해 확인한다.**

   **숫자 intensity는 연속적인 리뷰 강도 조절기가 아니라 호환용 모드 선택자다**: `0=off`,
   `1..66=single`, `67..100=iterative`다. 같은 구간의 숫자는 리뷰 라운드 수나 리뷰어 선택을
   바꾸지 않지만, 위험 정책의 최소값 계산과 같은 snapshot의 모드 전환 판정에는 영향을 줄 수 있다.
   `policy-preview`와 verdict에서는 `risk_floor`(위험 정책의 최소값), `effective_intensity`(요청·승인
   반영 후 값), `mode`(실제 실행 모드)를 별개로 읽는다. 사용자에게 물을 때도 임의의 점수 하향이 아니라
   `iterative -> single` 같은 모드 전환을 보여 주고, `off`는 리뷰 생략, `single`은 결정 라운드
   1회, `iterative`는 최대 3회라는 결과를 먼저 설명한다. 필요한 숫자는 기존 CLI 호환 값으로만 제시한다.

## tribunal 심사 단위 축소 (전역) — 면제 판단 원문

**면제는 경로 모양으로 판정하지 않는다.** "문서만 바뀌었다"도, "`docs/` 아래다"도 충분조건이 아니다:

- **basename 규칙이 문서 분기보다 먼저 평가된다.** `_HIGH_BASENAMES`와 `requirements*`·`dockerfile*`
  접두사가 앞서므로 `docs/requirements-guide.md`는 `dependency-or-deploy` 100이다.
- **status·kind가 경로와 무관하게 100을 덧씌운다.** rename·copy·type-change(`unsafe-status`),
  symlink·submodule, 바이너리가 그렇다. `docs/a.md` → `docs/b.md` **단순 이동**도 100/iterative다
  (실측: `unsafe-status:R100` + `mixed-risk-change`). 내용 수정만이면 같은 파일이 0/off다.
- **민감 접두사 아래 `.md`도 100이다.** `claude-md/`·`skills/`·`commands/` — 이 절을 담고 있는
  파일 자체가 그 예다.

그래서 면제 판단은 **설치본으로 해당 변경을 실제 resolve 해 본 뒤에만** 한다.

## 구현 전 접근 검증 (전역) — 근거

근거: 이슈 #48 설계가 적대적 리뷰 **3라운드**를 소모한 뒤 이슈에 원래 적혀 있던 더 단순한
제안으로 회귀했고, board-service 설계 초안은 CRITICAL 3건으로 전면 재작성됐다. 둘 다 코드를
쓰기 전 200단어 노트 한 번이면 걸러졌을 비용이다 (2026-08-24 /insights, 75세션).

## 판단 전 1차 출처 재확인 (전역) — 근거

근거: 이 원리를 촉발한 사례 여섯 건은 claude-config 이슈 #214에 모여 있다. 이슈 본문은 스냅샷 밖이다.

## 생성·수정 전 주변 열거 (전역) — 근거와 이슈 인용 확인 명령

근거: 리뷰어는 결함 부류의 인스턴스 하나를 보여줄 뿐 경계를 알려주지 않는다. 인스턴스만
고치면 같은 부류가 다른 경로로 살아남고, 다음 경로를 찾는 비용은 리뷰어 쪽이 훨씬 싸다 —
그러니 내가 먼저 세는 편이 싸다. 이슈도 같다: 기존 항목은 중복 방지보다, 내가 비목표로 뺀
축에 대한 **반례**를 이미 갖고 있을 때가 더 값지다.

이 패턴의 기록은 claude-config 이슈 #113·#121·#132·#135·#143에 있다. 스냅샷 밖인 것은 **이슈
본문뿐**이고, 다섯 이슈가 저장소 안에서 무엇에 닿는지는 아래로 확인된다. 명령은 **claude-config
체크아웃 루트에서** 실행하고, 출력이 아니라 **종료코드를 본다** — 2면 파일을 못 찾은 것(위치가
틀렸거나 인용된 경로가 옮겨졌다; stderr에 경고가 찍힌다)이고, 1이면 파일은 찾았는데 그 이슈가
사라진 것이다. 출력이 비지 않았다는 사실은 통과의 근거가 아니다.

**명령 하나가 주장 하나만 확인한다.** 파일이든 패턴이든 둘 이상을 한 명령에 묶으면 종료코드가
OR이 되어, 하나만 살아 있어도 0이 나오고 나머지가 사라진 것을 가려 준다. 그래서 이슈마다 명령이
따로 있고, #113·#143은 번호 형태가 아니라 머리의 이슈 URL 로 찾는다:

`grep -n 'issues/113' docs/superpowers/specs/2026-09-12-reviewer-evidence-bundle-design.md`
`grep -n 'issues/143' docs/superpowers/specs/2026-09-17-pre-pr-tribunal-v2-design.md`
`grep -n '#121' docs/superpowers/specs/2026-09-17-pre-pr-tribunal-v2-design.md`
`grep -n '#132' docs/superpowers/specs/2026-09-17-pre-pr-tribunal-v2-design.md`
`grep -n '#135' docs/superpowers/specs/2026-09-17-pre-pr-tribunal-v2-design.md`

줄번호도 개수도 적지 않는다. 인용 대상은 살아 있는 문서여서 위에 한 줄만 끼어들면 고정 줄번호가,
문장 하나만 늘면 고정 개수가 조용히 거짓이 된다 — 어느 쪽도 잡아 줄 테스트는 없다. **어느 절·어느
문단에 있다는 범위 주장도 적지 않는다** — grep은 절 경계를 모르므로 그런 주장은 위 명령으로
반증되지 않는다. 인용은 명령 하나와 그 명령이 확인하는 주장 하나로 적는다.
규칙의 근거는 위 메커니즘이고, 이력의 전문이 필요할 때만 트래커를 본다.

## 검증: 되돌리면 실패하는가 (전역) — 근거

근거: 어서션이 `EXIT=0` 만으로 통과해 변경을 전혀 검증하지 못한 사례, 그리고 `buggy_code` 23건이
최대 마찰 요인 (2026-08-24 /insights, 75세션).

## 음성 결과 보고 전 양성 대조 (전역) — 근거와 superpowers-extras와의 관계

근거: 음성 결과는 **"대상이 없다"와 "계측이 못 잡았다"를 구분하지 못한다.** 전제 변수를 판정값과
같은 출력에 찍지 않으면 둘은 같은 모양으로 보인다 — teardown 순서가 만든 오류를 대상 상태로,
로그를 지운 뒤의 빈 출력을 부재로, 어휘가 대상과 안 맞는 grep 의 0건을 미구현으로 읽게 된다.
네 경우 모두 판정값 옆에 전제 변수가 찍혀 있었으면 즉시 갈렸다.

이 저장소는 같은 계약을 이미 갖고 있다 —
`skills/superpowers-extras/references/verification-before-completion.md`가 "양성 대조가
없으면 *차단됨*과 *도달한 적 없음*은 구별되지 않는다"를 명시하고, 감시·폴링·필터의 침묵을 믿기
전에 양성 대조를 요구하며, 증거 표와 Common Failures에 같은 실패를 올려 둔다. 이 절은 그 계약을 계측·실기 쪽으로 확장한 것이다. **둘이 어긋나면 그 파일이 정본이고,
이 절을 고칠 때 그 파일도 같이 본다.** 스냅샷 밖인 것은 이 일반화를 촉발한 외부 세션 기록뿐이며,
규칙의 근거는 위 메커니즘이다.

## 탐색 위임 (컨텍스트 보존, 전역) — 근거

근거: 세션 사망(context limit)의 주범은 탐색 출력의 본 스레드 누적 — 실측 Bash 12,787회
vs Read 646회 (2026-08-24 /insights, 75세션). 위임은 사망 빈도 자체를 줄이는 수단이다.

## tribunal 심사 단위 축소 (전역) — 근거

근거: 큰 단위를 한 번에 올려 두 lifecycle에서 6라운드를 소진하고 머지 없이 폐기한 사례가 있다
(claude-config #136). 이 저장소가 심사 수정에 쓴 커밋 수는 지금 셀 수 있다 —
`git log --all --oneline --grep='review-fix round' | wc -l`. 고정 숫자는 곧 낡으므로 적지 않는다.
구조적 원인과 개선안은 이슈 #147에 있다. #136이 무엇을 기여했는지는
`docs/superpowers/specs/2026-09-17-pre-pr-tribunal-v2-design.md`가 기록하지만, **`git grep -n -I -E
'#147' -- .` 로 걸리는 것은 이 문단 자신뿐이다** — 두 이슈의 본문은 어느 쪽이든 스냅샷 밖이다.

## 리뷰·검증 예산 (전역) — 근거

근거: 2026-10-13 personal-ops 세션(작업 10개)에서 리뷰·수정·재리뷰가 약 90분으로 첫 구현 약
84분과 같은 수준이었고, 사용자가 세션 중간에 범위를 직접 줄여야 했다(claude-config #205).
