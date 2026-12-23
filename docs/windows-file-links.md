# Windows Terminal에서 빌드 서버 파일 열기

전체 설치 후 빌드 서버의 `~/.config/claude-config/windows-file-links.json`에 확인한 매핑을 기록한다. 최상위 키는 그 서버에서 `python3 -c 'import socket; print(socket.gethostname())'`으로 얻은 값이다. 아래 주소와 경로는 가상 예시다.

```json
{
  "build-node": {
    "ssh_alias": "build.example.invalid",
    "smb_root": "/build/output",
    "smb_host": "files.example.invalid",
    "smb_share": "build-share"
  }
}
```

`ssh_alias`는 Windows의 VS Code Remote SSH에서 사용하는 별칭 또는 `user@host` 대상이다. `smb_root`는 해당 공유의 루트에 대응하는 서버 디렉터리다. 편집 파일만 제공하는 서버는 `ssh_alias`만, 문서 공유만 제공하는 서버는 `smb_`로 시작하는 세 항목만 기록할 수 있다. Windows 탐색기나 VS Code에서 원본을 열어 확인한 값을 사용한다.

Windows 수신기를 쓰는 호스트에는 설정에 정수형 `receiver_port`를 추가한다. 수신기의 기본 포트인 8765를 쓰더라도 값을 적는다. 값이 없으면 `--register`가 주소를 출력하지 않고 종료 코드 2로 끝나므로, PDF·Word·PowerPoint는 제목 링크만 표시한다. 편집 파일의 `VS Code로 열기` 링크에는 이 값이 필요 없다. Windows 시작 바로가기의 `-ListenPort`와 값을 맞춘다. 시작 등록 스크립트에 `-ListenPort 8766`을 주면 기존 바로가기도 갱신된다.

## 답변에 표시하는 링크

열어 볼 파일을 안내하는 답변은 요청이 없어도 첫 답변부터 제목 링크와 Windows 링크를 한 줄에 함께 둔다. 매핑으로 확인되지 않는 파일에는 제목 링크만 둔다.

| 파일 | Claude Code | Codex CLI |
|---|---|---|
| PDF·Word·PowerPoint | `Windows에서 열기`, `--register`가 출력한 로컬 HTTP 주소 | 같음 |
| 편집 파일(`.md`, `.txt`, 소스) | `VS Code로 열기`, `--copy`가 출력한 `vscode://` 주소 | 제목 링크만 두고 짧은 Windows 링크가 없다고 밝힌다 |
| 그 밖의 파일(Excel, 이미지, 압축 파일) | 제목 링크만 둔다 | 같음 |

SSH로 접속한 Claude Code는 터미널의 링크 지원을 감지하지 못하면 링크를 `이름 (주소)` 글자로 출력한다. 터미널이 OSC 8 링크를 지원하면 `FORCE_HYPERLINK=1`을 셸 환경이나 `~/.claude/settings.json`의 `env`에 설정해 이름만 보이는 링크로 출력할 수 있다. [Claude Code 환경 변수](https://code.claude.com/docs/en/env-vars)

제목 링크는 서버의 절대 경로다. Codex CLI는 클릭하면 내장 파일 뷰어로 연다. Claude Code 2.1.355 터미널과 Claude 모바일 앱(Android)에서는 눌러도 열리지 않았다.

## Windows용 짧은 링크 시험

Markdown 보고서 한 개를 선택해 Windows PC의 VS Code Remote SSH로 여는 시험이다. 답변에는 기존 터미널용 제목 링크를 유지하고, 그 옆에 로컬 HTTP 주소를 대상으로 한 `Windows에서 열기` 링크를 둔다.

1. 서버 설정에 `"receiver_port": 8765`를 추가하고 `python3 ~/.claude/scripts/windows-file-link.py --register '/build/output/report.md' --line 12 --column 3`을 실행한다. 출력된 주소의 마지막 부분이 등록 ID다. 서버는 호스트와 파일 위치를 `~/.config/claude-config/windows-report-links/<ID>.json`에 저장한다.
2. Windows PC에서 저장소의 `scripts/windows-report-link.ps1`과 해당 JSON 파일을 로컬 폴더로 복사한다. Windows PowerShell에서 아래 예시처럼 실행하고 창을 열어 둔다. VS Code와 Remote SSH가 해당 호스트에서 작동해야 한다.
3. Windows Terminal에서 등록 시 출력된 링크를 Ctrl+클릭한다. 이 주소의 `127.0.0.1`은 링크를 클릭한 Windows PC다. VS Code에서 원격 호스트, 파일명과 커서 위치를 확인한다. 시험이 끝나면 실행 중인 PowerShell 창을 닫는다. 수신기를 계속 쓰지 않으면 `receiver_port`도 지운다.

```powershell
.\windows-report-link.ps1 -Record '.\<ID>.json'
```

Linux에서 PowerShell 7.4.13으로 수신기를 실행하고 Chromium으로 등록 주소를 열었다. 대체 편집기에서 전달받은 원격 호스트, 절대 경로, 줄·열이 레코드와 일치했다. 등록되지 않은 ID 및 일반 탐색이 아닌 요청은 거부됐다. 이 검증에는 Windows PowerShell 5.1 및 실제 VS Code GUI가 포함되지 않는다.

처음 등록한 Markdown 보고서는 시작 시 읽은 레코드로 연다. 아래 문서 설정을 추가하면 같은 수신기가 새로 등록한 PDF, Word, PowerPoint도 Windows 기본 앱으로 연다.

### PDF·Word·PowerPoint 등록

1. 현재 사용자만 쓸 수 있는 서버 레코드 디렉터리를 Windows에서 SMB로 읽을 수 있어야 한다. 수신기 PC의 `report.json` 옆에 `documents.json`을 둔다. `registry`는 레코드 디렉터리, `share`는 허용한 문서 공유 루트다. 아래 예시는 가상 값이다.
2. 기존 자동 시작 설치를 갱신할 때는 새 수신기를 `open.ps1`로 준비하고, `documents.json` 및 `scripts/update-windows-report-documents.ps1`과 함께 Windows 임시 폴더로 복사한다. 그 폴더에서 업데이트 스크립트를 실행하면 기존 수신기와 자동 시작 바로가기를 사용해 다시 시작한다.
3. 서버에서 `python3 ~/.claude/scripts/windows-file-link.py --register '/build/output/회의 자료(1).pptx'`를 실행한다. 출력된 짧은 주소를 기존 터미널용 파일 링크 옆의 **Windows에서 열기** 대상으로 사용한다. 새 문서를 추가할 때마다 Windows 설치를 갱신할 필요는 없다. 같은 대상을 다시 등록하면 가장 오래된 기존 레코드의 주소를 그대로 출력하므로 레코드가 늘지 않는다. Markdown은 줄과 열까지 같아야 같은 대상이다.

```json
{
  "registry": "\\\\files.example.invalid\\private-registry\\windows-report-links",
  "share": "\\\\files.example.invalid\\build-share"
}
```

업데이트가 `Windows document links are ready.`를 출력하면 바로 열 수 있다. `Update installed. Port 8765 is unavailable.`이면 파일 설치는 끝났고 활성화만 보류된 상태다. 기존 수신기가 종료되어 포트가 비면 시작 폴더의 바로가기를 실행하거나 다음 로그인 때 자동 시작을 이용한다. 포트를 다른 프로그램이 계속 사용하면 다음 로그인에도 수신기를 시작할 수 없다. 포트 점유로 활성화가 보류되면 출력된 `rollback-...` 폴더에 이전 파일이 보관된다.

기존 수신기의 종료 시간이 초과되면 설치 파일을 교체하기 전에 업데이트를 중단한다. 파일 교체나 새 수신기 기동에 실패하면 이전 스크립트와 설정을 복원하고, 업데이트 과정에서 종료한 기존 수신기를 다시 시작한다. 복구 자체가 실패하면 오류 메시지에 백업 폴더가 표시된다.

Chromium과 PowerShell 수신기로 PDF·DOCX·PPTX 주소 세 개를 차례로 열어 기본 앱 호출에 전달되는 UNC 경로를 확인했다. Windows 파일 조회와 앱 실행은 이 검사에서 대체 함수를 사용했다.

Windows PC에서는 8765 포트를 사용할 수 없어 설치된 수신기를 8766으로 실행했다. 사용자가 짧은 링크 세 개를 눌러 R3 PDF·Word 원본과 시험용 PowerPoint 파일이 모두 열렸다고 확인했다. 다음 로그인 시 8765를 사용하는 자동 시작 결과는 미확인이다.

지원 문서 확장자는 `.pdf`, `.doc`, `.docx`, `.ppt`, `.pptx`다. 파일을 열려면 Windows 계정에 해당 공유의 읽기 권한이 있어야 한다.

## 로그인할 때 자동 시작

Windows PC에서 짧은 링크를 눌러 보고서가 실제 VS Code에서 열리는 것을 확인했다. 수신기를 앞선 설치 예시와 같이 `%LOCALAPPDATA%\ClaudeConfig\Report26`에 복사했다면 다음 블록을 Windows PowerShell에서 한 번 실행한다. 현재 사용자 시작 폴더에 바로가기 하나를 만들거나 갱신한다. 다음 로그인부터 창을 숨겨 실행한다.

서버의 `scripts/install-windows-report-startup.ps1`을 수신기 폴더에 복사한 뒤 실행한다.

```powershell
$dir = Join-Path $env:LOCALAPPDATA 'ClaudeConfig\Report26'
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "$dir\install-windows-report-startup.ps1"
```

자동 시작을 해제하려면 `Win+R`에서 `shell:startup`을 열고 `ClaudeConfig Report26` 바로가기를 삭제한다.

## Windows PowerShell에서 원본 열기

Codex CLI 0.178.0의 실제 화면에서 Markdown 제목은 일반 텍스트로 표시되고 괄호 안의 긴 VS Code URI만 파란 링크로 표시됐다. 사용자는 줄이 바뀐 지점에서 클릭 대상이 잘린다고 확인했다. 26단계 Markdown 보고서의 짧은 로컬 HTTP 링크는 Windows에서 검증했다. 다음 PowerShell 예시는 클릭이 실패하거나 사용자가 명령을 요청했을 때 사용한다. 아래는 가상 매핑 예시다.

```powershell
$share = '\\files.example.invalid\build-share'
$folder = Join-Path $share 'release/docs'
$path = Join-Path $folder '검토 자료(1).pdf'
$file = Get-Item -LiteralPath $path -ErrorAction Stop
Invoke-Item -LiteralPath $file.FullName
```

편집 파일은 Windows에 설치된 VS Code CLI와 Remote SSH를 사용해 직접 열 수 있다. 긴 서버 경로는 나누어 입력한다.

```powershell
$remote = 'ssh-remote+editor@build.example.invalid'
$folder = '/build/output/release'
$file = "$folder/검토 자료(1).md"
code --remote $remote --goto "${file}:12:3"
```

## SSH 셸 출력 확인

SSH로 접속한 일반 셸에서 다음과 같이 실행한다.

```sh
python3 ~/.claude/scripts/windows-file-link.py --copy '/build/output/검토 자료(1).pdf'
python3 ~/.claude/scripts/windows-file-link.py '/build/output/source.md' --line 12 --column 3
```

첫 명령은 탐색기 주소창에 붙여 넣을 UNC 경로를 출력한다. Windows Terminal에서는 원격 공유의 file URI 클릭이 제한된다. [Microsoft Terminal #19236](https://github.com/microsoft/terminal/issues/19236)

두 번째 명령은 OSC 8 링크에 짧은 표시명을 붙여 출력한다. Windows Terminal에서 Ctrl을 누른 채 표시명을 클릭한다. 클릭이 동작하지 않으면 같은 명령에 `--copy`를 붙인다. 출력된 UNC 경로는 Windows 탐색기 주소창에, VS Code URI는 Windows 실행 창(Win+R)에 붙여 넣는다.

## 실제 환경에서 확인할 항목

1. Windows Terminal과 Codex 버전, 일반 창과 분할 창 각각의 열 수(`tput cols`), SSH 대상과 사용한 클릭 조합을 기록한다.
2. 새 Codex 세션 두 곳에서 같은 파일을 요청한다. PDF·Word·PowerPoint의 첫 응답에는 기본 링크와 별도의 짧은 Windows 링크가 있는지, 편집 파일의 첫 응답에는 기본 링크와 짧은 링크가 없다는 안내가 있는지, 긴 URI가 보이는지 기록한다. 매핑이 없는 호스트에서는 기본 링크만 나와야 한다.
3. 각 창에서 ASCII 이름과 한글·공백·괄호가 들어간 긴 이름으로 PDF, Word, 편집 파일을 시험한다. 표시명, 클릭 결과, 실제로 열린 원본 경로와 앱을 각각 기록한다. 편집 파일은 원격 호스트 및 줄·열까지 대조한다.
4. 클릭이 실패하면 같은 파일을 복사 경로로 연 결과도 기록한다. 표시명이 짧게 나왔다는 사실만으로 원본이 열렸다고 판정하지 않는다.


## 2026-12-17 확인 결과

Codex CLI 0.178.0에서 읽기 전용 `codex exec --ephemeral` 세션 두 개를 시작했다. 각 세션에 Windows Terminal SSH 환경이라고 명시하고 같은 한글·공백·괄호 파일의 1행 1열을 요청했다. 두 첫 응답 모두 기본 파일 링크와 줄·열이 지정된 셸 명령을 제공했고, 전체 VS Code URI를 노출하지 않았다.

PowerShell을 첫 응답에 제공하도록 변경한 뒤, 새 Codex 세션 두 곳에서 같은 PDF(한글·공백·괄호 이름)와 ASCII 텍스트 파일의 2행 3열을 요청했다. 두 응답 모두 기본 링크 두 개와 검증된 공유·SSH 대상의 PowerShell 명령을 제공했다. PDF 명령에는 `Invoke-Item -LiteralPath`, 편집 명령에는 `--goto`와 `:2:3`이 있었고 전체 URI 노출은 없었다.

서버에서 기존 PDF와 Word의 UNC 경로, 편집 파일의 VS Code URI를 사용자 제공 대상과 대조해 세 건 모두 일치를 확인했다. Windows 사용자 실측에서 두 문서의 UNC 경로는 탐색기에서 찾을 수 없었고, SSH 셸에서 출력한 VS Code 링크는 줄바꿈 지점에서 잘렸다. 같은 Windows PC의 PowerShell에서 공유 루트를 조회하고 상위 폴더를 열거하자 Word(275,221바이트)와 PDF(655,760바이트)가 모두 보였다. 각 파일 객체의 `FullName`을 `Invoke-Item -LiteralPath`에 넘겨 두 원본을 열었고, `code --remote … --goto`로 메일 초안도 열었다. 사용자가 세 파일의 열림을 확인했다. 탐색기 붙여넣기 실패 원인, 창 너비별 클릭 동작, 편집기 커서 위치는 이번 결과로 확인하지 못했다.

후속 확인에서 현재 세션의 SSH 의사 터미널 크기는 92열 × 43행이었다. 일반 창과 분할 창 중 어느 쪽인지, 앞선 클릭 당시에도 같은 크기였는지는 확인되지 않았다. Windows Terminal 버전도 미확인이다.

후속 실측에서 8765 링크로는 열리지 않았다. 세 문서가 열린 8766을 이 호스트의 링크 생성 포트로 설정했다. 사용자가 Windows 시작 바로가기를 8766으로 변경하고 재부팅 없이 바로가기를 실행한 뒤 PDF 링크가 열린 것을 확인했다. 로그아웃 후 재로그인에 의한 자동 실행은 별도로 실측하지 않았다.

최종 8766 설정에서 수신기가 켜져 있음을 명시하고 새 Codex 세션 두 곳에 같은 시험용 PDF를 요청했다. 두 첫 응답 모두 터미널용 제목 링크와 별도의 8766 Windows 링크를 제공했다. 각 ID의 등록 경로를 원본과 대조했다.

## 2026-12-22 확인 결과

Windows를 언급하지 않고 같은 PDF와 텍스트 파일을 안내해 달라고 새 세션에 요청했다. 조건마다 두 번씩 실행했다.

| 도구 | 변경 전 지침 | 변경 후 지침 |
|---|---|---|
| Claude Code 2.1.355 | 두 파일 모두 두 링크를 표시했다. PDF는 `file://` 주소였다. | 두 파일 모두 두 링크를 표시했다. PDF는 로컬 HTTP 주소였다. |
| Codex CLI | 두 파일 모두 제목 링크만 표시했다. | PDF에 로컬 HTTP 링크를 붙였고, 텍스트 파일에는 짧은 Windows 링크가 없다고 밝혔다. |

Claude Code는 File links 절만 바꿔 시스템 프롬프트에 넣었다. Codex의 변경 후 지침은 프로젝트 `AGENTS.md`로 미리 본 결과다. 이 시험의 샌드박스에는 레코드 폴더 쓰기를 허용했다. 전역 설치 후의 새 세션은 아직 확인하지 않았다.

리뷰 후 지침에 등록 오류 처리와 그 밖의 파일 기준을 추가하고 Excel 파일을 포함해 다시 요청했다. 레코드 폴더 쓰기를 허용하지 않은 `codex exec` 세션 두 개는 PDF 등록에 실패했고, 두 답변 모두 제목 링크 옆에 실패 사실을 밝혔다. Claude Code 세션 한 개는 PDF와 텍스트 파일에 두 링크를 표시했다. 세 답변 모두 Excel 파일에는 제목 링크만 두었다. Codex에서 새 문서의 Windows 링크를 만들려면 등록 명령을 승인하거나 샌드박스의 `writable_roots`에 `~/.config/claude-config/windows-report-links`를 절대 경로로 추가한다. Codex CLI 0.179.0에서 이 폴더만 허용했을 때 새 PDF가 등록됐다. 상위 폴더 쓰기는 레코드 폴더를 처음 만들 때만 필요하며, 샌드박스 밖에서 한 번 등록하면 폴더가 만들어진다.

사용자 화면에서 SSH로 접속한 Claude Code의 링크는 `이름 (주소)` 글자로 나왔다. 의사 터미널에서 환경별로 한 번씩 출력한 결과도 같았고, `FORCE_HYPERLINK=1`에서는 파일, `http://`, `vscode://` 링크가 모두 OSC 8로 나왔다. 사용자는 이 설정으로 다시 연 세션에서 Windows 링크가 Shift 없이 클릭으로 열렸다고 확인했다. 이때는 링크별 결과를 기록하지 못했다.

이후 사용자가 WezTerm에서 SSH로 접속해 `FORCE_HYPERLINK=1`을 설정한 Claude Code 2.1.355 세션의 링크를 형식별로 눌렀다. WezTerm 버전은 기록하지 않았고, Windows Terminal에서는 확인하지 않았다.

| 링크 | 결과 |
|---|---|
| PDF의 `Windows에서 열기`(로컬 HTTP 주소) | 원본 PDF가 열렸다. |
| 편집 파일의 `VS Code로 열기`(`vscode://` 주소) | VS Code가 열리고 커서가 지정한 142행에 있었다. |

제목 링크는 의사 터미널에 마우스 입력을 보내 확인했다. Codex CLI 0.179.0에서는 한글·괄호 이름과 작업 폴더 밖 파일을 포함한 네 링크가 각 파일의 내용을 내장 뷰어에 표시했다. Claude Code 2.1.355에서는 `FORCE_HYPERLINK` 설정과 관계없이 파일 내용이 표시되지 않았다. Claude Code는 사용자 설정과 플러그인을 제외한 상태로 시험했다. 사용자가 Claude 모바일 앱(Android)에서 작업 폴더 안팎의 제목 링크 세 개를 눌렀을 때도 열리지 않았다.
