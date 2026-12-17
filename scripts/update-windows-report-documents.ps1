# Update the signed-in user's existing Report26 receiver and restart its shortcut.
$ErrorActionPreference = 'Stop'
$dir = Join-Path $env:LOCALAPPDATA 'ClaudeConfig\Report26'
$scriptPath = (Get-Item -LiteralPath "$dir\open.ps1").FullName
$recordPath = (Get-Item -LiteralPath "$dir\report.json").FullName
$startup = [Environment]::GetFolderPath('Startup')
$shortcut = (Get-Item -LiteralPath "$startup\ClaudeConfig Report26.lnk").FullName
$listenPort = 8765
$shortcutArgs = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcut).Arguments
if ($shortcutArgs -match '(?i)(?:^|\s)-ListenPort\s+(\d+)(?=\s|$)') {
    $listenPort = [int] $Matches[1]
    if ($listenPort -lt 1024 -or $listenPort -gt 65535) { throw 'Invalid receiver port in the startup shortcut.' }
}
$source = (Get-Item -LiteralPath "$PSScriptRoot\open.ps1").FullName
$settings = (Get-Item -LiteralPath "$PSScriptRoot\documents.json").FullName
$configPath = Join-Path $dir 'documents.json'
if ($source -eq $scriptPath) { throw 'Run the update from a separate staging folder.' }

# Restore the previous file pair if either copy fails.
$oldScript = [IO.File]::ReadAllBytes($scriptPath)
$hadConfig = [IO.File]::Exists($configPath)
if ($hadConfig) { $oldConfig = [IO.File]::ReadAllBytes($configPath) }

function Test-PortAvailable {
    $probe = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $listenPort)
    try {
        $probe.ExclusiveAddressUse = $true
        $probe.Start()
        return $true
    }
    catch [Net.Sockets.SocketException] {
        if ($_.Exception.SocketErrorCode -in @('AddressAlreadyInUse', 'AccessDenied')) { return $false }
        throw
    }
    finally { $probe.Stop() }
}

function Get-InstalledListener {
    $listeners = @(Get-NetTCPConnection -State Listen |
        Where-Object { $_.LocalPort -eq $listenPort -and $_.LocalAddress -eq '127.0.0.1' })
    if ($listeners.Count -ne 1) { return }
    $ownerId = $listeners[0].OwningProcess
    $process = Get-Process -Id $ownerId -ErrorAction SilentlyContinue
    if ($null -eq $process) { return }
    $null = $process.Handle
    $details = Get-CimInstance Win32_Process -Filter "ProcessId = $ownerId"
    $fileArg = '(?i)(?:^|\s)-File\s+"?' + [regex]::Escape($scriptPath) + '"?(?=\s|$)'
    $recordArg = '(?i)(?:^|\s)-Record\s+"?' + [regex]::Escape($recordPath) + '"?(?=\s|$)'
    if (-not $process.HasExited -and $process.Path -eq $exe -and $null -ne $details -and
        $details.CommandLine -match $fileArg -and $details.CommandLine -match $recordArg) {
        return $process
    }
}

$exe = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$previous = $null
if (-not (Test-PortAvailable)) {
    try { $previous = Get-InstalledListener }
    catch { Write-Verbose "Listener identity unavailable: $_" }
}
try {
    Copy-Item -LiteralPath $settings -Destination $configPath -Force
    Copy-Item -LiteralPath $source -Destination $scriptPath -Force
}
catch {
    [IO.File]::WriteAllBytes($scriptPath, $oldScript)
    if ($hadConfig) { [IO.File]::WriteAllBytes($configPath, $oldConfig) }
    elseif ([IO.File]::Exists($configPath)) { [IO.File]::Delete($configPath) }
    throw
}

if ($null -ne $previous -and -not $previous.HasExited) {
    try { $previous.Kill() }
    catch { if (-not $previous.HasExited) { throw } }
    if (-not $previous.WaitForExit(5000)) { throw 'Update installed. Previous receiver is still running.' }
}
if (-not (Test-PortAvailable)) {
    Write-Output "Update installed. Port $listenPort is unavailable. The startup shortcut will retry at sign-in."
    return
}

# Only the child that actually bound the port may announce readiness.
$info = New-Object Diagnostics.ProcessStartInfo
$info.FileName = $exe
$info.Arguments = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File `"$scriptPath`" -Record `"$recordPath`" -ListenPort $listenPort"
$info.UseShellExecute = $false
$info.CreateNoWindow = $true
$info.RedirectStandardOutput = $true
$child = [Diagnostics.Process]::Start($info)
try {
    $read = $child.StandardOutput.ReadLineAsync()
    if ($read.Wait(10000) -and $read.Result -like 'Windows report link is ready: *' -and -not $child.HasExited) {
        Write-Output 'Windows document links are ready.'
    } else {
        throw 'Update installed, but the new receiver did not report readiness. Check the startup shortcut.'
    }
}
finally { $child.Dispose() }
