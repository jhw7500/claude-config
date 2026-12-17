param([ValidateRange(1024, 65535)][int] $ListenPort = 8765)
$ErrorActionPreference = 'Stop'
$dir = Join-Path $env:LOCALAPPDATA 'ClaudeConfig\Report26'
$script = (Get-Item -LiteralPath "$dir\open.ps1" -ErrorAction Stop).FullName
$record = (Get-Item -LiteralPath "$dir\report.json" -ErrorAction Stop).FullName
$startup = [Environment]::GetFolderPath('Startup')
$link = (New-Object -ComObject WScript.Shell).CreateShortcut("$startup\ClaudeConfig Report26.lnk")
if (-not $PSBoundParameters.ContainsKey('ListenPort') -and $link.Arguments -match '(?i)(?:^|\s)-ListenPort\s+(\d+)(?=\s|$)') {
    $ListenPort = [int] $Matches[1]
}
$link.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$link.Arguments = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File `"$script`" -Record `"$record`" -ListenPort $ListenPort"
$link.WindowStyle = 7
$link.Save()
if (-not (Test-Path -LiteralPath $link.FullName)) { throw 'Startup shortcut was not saved.' }
Write-Output 'Report26 will start automatically at sign-in.'
