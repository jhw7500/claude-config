# Windows PC checks — Windows PC 확인 (전역)

> Situational guidance split from `claude-md/global-guidance.md`, which only says when to read this
> file. This file is the canonical text of the rule.

**Trigger**: the user asks to check or run something on their Windows PC. Examples: "윈도우에서
확인해줘", "PC에서 COM 포트 봐줘".

**Precondition**: `~/.claude/scripts/win-ps` is installed and `~/.ssh/config` has the alias `winpc`
with a key that needs no password. If either is missing, say so and stop; do not guess an address or
an account, and never write the real values into a repository, an issue or a document.

## Run

Pass a PowerShell file, or a script on standard input. Quote the heredoc delimiter so that the shell
leaves `$` alone.

```bash
~/.claude/scripts/win-ps check.ps1
~/.claude/scripts/win-ps <<'PS'
Get-PnpDevice -Class Ports -PresentOnly | Format-List FriendlyName, Status
PS
```

- **Exit code**: `exit N` returns N (0–255). Without `exit`, it is the code of the last program that ran,
  and never 0 if PowerShell reported an error.
- **Connection failure**: code 255 with the message `winpc에 접속하지 못했습니다`. Nothing ran. The line
  from `ssh` above it may show the PC's address: keep it out of anything you publish.
- Errors and warnings go to standard error. Lines end in CRLF; wide tables are cut, so use
  `Format-List` or `ConvertTo-Csv` for long values.
- With `$ErrorActionPreference = 'Stop'`, a program that writes to standard error also ends the script.
- A script can be up to 100,000 bytes. Nobody can answer a prompt, so pass every value in the script.

## What needs a question

The user's account on the PC may have administrator rights, and nothing technical enforces this table.
Ask in the conversation, not through a tool approval prompt: some sessions have those prompts turned
off.

| Action on the PC or a connected board | Do |
|---|---|
| Read files, devices, processes, logs or settings | Run it at once |
| Install, change a setting, write or delete a file, restart, end a program, or send anything to a serial port | Ask first, also in an unattended run, unless the user's request already names that exact action and target. One answer covers only what you described |
| Flash a board image or write an eFuse | Ask every single time, right before it, naming the board, the image or fuse value, and the port. The request itself, an earlier yes or an unattended run does not count |

A request that leaves a choice open, such as which version to install or how, does not name the exact
action: read what you need, then ask. If you cannot tell which row applies, ask first.

## Serial ports and `uuu`

Before you use a COM port or run `uuu`, look for others that use them:

```bash
pgrep -ax ssh | grep winpc   # other sessions on this server
~/.claude/scripts/win-ps <<'PS'
Get-CimInstance Win32_Process | Where-Object {
  $_.Name -match '^(uuu|ttermpro|putty|plink|MobaXterm|SecureCRT|adb|fastboot)' -or
  ($_.Name -eq 'powershell.exe' -and $_.CommandLine -match '-EncodedCommand' -and $_.ProcessId -ne $PID)
} | Format-List Name, ProcessId, CreationDate, CommandLine
PS
```

A `powershell.exe` row is a `win-ps` script that is still running, perhaps left behind by a stopped
call. The row does not show what the script uses.

If one is using the port or the board, or you cannot tell which port an open terminal program or a
running script holds, stop and tell the user. Do not end that program. Do not open a port just to
test it: opening it can reset some boards.

## After a stop

Stopping `win-ps` on the server, also by a timeout, does not stop the program on the PC. Before you try
again, check whether it is still running there. If it is, wait for it or tell the user. Ending it needs
the question in the table, even if your own call started it: the list does not show which call that was.

## Codex

Many sessions run `win-ps` without any approval prompt, because the sandbox is off or allows the
network. The table above is then the only check. Where the sandbox blocks the network, `win-ps` reports
a connection failure after the line `socket: Operation not permitted`: ask for approval to run that one
command outside the sandbox, and do not add a rule that always allows it.
