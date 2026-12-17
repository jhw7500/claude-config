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

function Stop-Receiver($process) {
    if ($process.HasExited) { return }
    try { $process.Kill() }
    catch { if (-not $process.HasExited) { throw } }
    if (-not $process.WaitForExit(5000)) { throw 'Receiver termination timed out.' }
}

function Start-Receiver {
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $exe
    $info.Arguments = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File `"$scriptPath`" -Record `"$recordPath`" -ListenPort $listenPort"
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $child = [Diagnostics.Process]::Start($info)
    try {
        $read = $child.StandardOutput.ReadLineAsync()
        if (-not $read.Wait(10000) -or $read.Result -notlike 'Windows report link is ready: *' -or $child.HasExited) {
            throw 'Receiver did not report readiness.'
        }
    }
    catch {
        Stop-Receiver $child
        throw
    }
    finally { $child.Dispose() }
}

$exe = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$lockPath = Join-Path $dir 'update.lock'
$lock = [IO.FileStream]::new($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite,
    [IO.FileShare]::None, 1, [IO.FileOptions]::DeleteOnClose)
$backup = Join-Path $dir ('rollback-' + [guid]::NewGuid().ToString('N'))
$previous = $null
$filesChanged = $false
$keepBackup = $false
try {
    if (-not (Test-PortAvailable)) {
        try { $previous = Get-InstalledListener }
        catch { Write-Verbose "Listener identity unavailable: $_" }
    }
    $null = [IO.Directory]::CreateDirectory($backup)
    $savedScript = Join-Path $backup 'open.ps1'
    $savedConfig = Join-Path $backup 'documents.json'
    [IO.File]::Copy($scriptPath, $savedScript)
    $hadConfig = [IO.File]::Exists($configPath)
    if ($hadConfig) { [IO.File]::Copy($configPath, $savedConfig) }
    try {
        if ($null -ne $previous) { Stop-Receiver $previous }
        $filesChanged = $true
        Copy-Item -LiteralPath $settings -Destination $configPath -Force
        Copy-Item -LiteralPath $source -Destination $scriptPath -Force
        if ($null -eq $previous -and -not (Test-PortAvailable)) {
            Write-Output "Update installed. Port $listenPort is unavailable. The startup shortcut will retry at sign-in."
            $keepBackup = $true
            Write-Output "Previous files saved in $backup"
            return
        }
        Start-Receiver
        Write-Output 'Windows document links are ready.'
    }
    catch {
        $updateError = $_
        try {
            if ($filesChanged) {
                [IO.File]::Copy($savedScript, $scriptPath, $true)
                if ($hadConfig) { [IO.File]::Copy($savedConfig, $configPath, $true) }
                else { [IO.File]::Delete($configPath) }
            }
            if ($null -ne $previous -and $previous.HasExited) { Start-Receiver }
        }
        catch {
            $keepBackup = $true
            throw "Update failed ($updateError). Recovery failed ($_). Previous files saved in $backup"
        }
        throw $updateError
    }
}
finally {
    try {
        if (-not $keepBackup -and [IO.Directory]::Exists($backup)) { [IO.Directory]::Delete($backup, $true) }
    }
    finally { $lock.Dispose() }
}
