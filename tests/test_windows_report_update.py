"""Exercise free and busy ports with a persistent stale Windows listener snapshot."""
from pathlib import Path
import os
import shutil
import socket
import subprocess

import pytest


UPDATER = Path(__file__).resolve().parents[1] / "scripts/update-windows-report-documents.ps1"


WINDOWS_STUBS = r"""
$ErrorActionPreference = 'Stop'
function New-Object($TypeName, $ComObject) {
    if ($ComObject -eq 'WScript.Shell') {
        $stub = [pscustomobject]@{}
        $stub | Add-Member ScriptMethod CreateShortcut { param($path) [pscustomobject]@{Arguments="-ListenPort $env:TEST_PORT"} }
        return $stub
    }
    Microsoft.PowerShell.Utility\New-Object $TypeName
}
function Get-Item([string]$LiteralPath) {
    if ($LiteralPath.EndsWith('ClaudeConfig Report26.lnk')) {
        return [pscustomobject]@{FullName='mock-shortcut'}
    }
    Microsoft.PowerShell.Management\Get-Item -LiteralPath $LiteralPath
}
function Get-NetTCPConnection($State) {
    [pscustomobject]@{LocalPort=[int]$env:TEST_PORT; LocalAddress='127.0.0.1'; OwningProcess=43016}
}
function Get-Process($Id, $ErrorAction) {
    if ($Id -ne 43016) { throw 'unexpected PID' }
    return $null
}
"""


@pytest.mark.skipif(os.name != "posix" or not shutil.which("pwsh"), reason="requires POSIX and pwsh")
@pytest.mark.parametrize("busy", [False, True])
def test_update_with_persistent_stale_pid(tmp_path, reserved_port, busy):
    install = tmp_path / "ClaudeConfig" / "Report26"
    install.mkdir(parents=True)
    (install / "open.ps1").write_text("old")
    (install / "report.json").write_text("{}")
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "documents.json").write_text("{}")
    (stage / "open.ps1").write_text("new")
    fake_windows = tmp_path / r"Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    fake_windows.write_text(
        "#!/usr/bin/env python3\nimport os, socket, time\n"
        "s = socket.socket()\ns.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        "s.bind(('127.0.0.1', int(os.environ['TEST_PORT'])))\ns.listen()\n"
        "print('Windows report link is ready: test receiver', flush=True)\ntime.sleep(0.5)\n"
    )
    fake_windows.chmod(0o700)
    harness = tmp_path / "run.ps1"
    harness.write_text(WINDOWS_STUBS + '& $args[0]', encoding="utf-8")
    with socket.socket() as listener:
        if busy:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", reserved_port))
            listener.listen()
        updater = stage / "update.ps1"
        shutil.copyfile(UPDATER, updater)
        result = subprocess.run(
            ["pwsh", "-NoProfile", "-File", str(harness), str(updater)],
            env=dict(os.environ, LOCALAPPDATA=str(tmp_path), SystemRoot=str(tmp_path / "Windows"),
                     TEST_PORT=str(reserved_port)), capture_output=True, text=True, timeout=15,
        )
        if busy:
            assert listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 1
    assert result.returncode == 0, result.stderr
    assert (install / "open.ps1").read_text() == "new"
    assert (install / "documents.json").read_text() == "{}"
    if busy:
        assert "retry at sign-in" in result.stdout
        assert "links are ready" not in result.stdout
    else:
        assert "Windows document links are ready." in result.stdout


@pytest.mark.skipif(os.name != "posix" or not shutil.which("pwsh"), reason="requires POSIX and pwsh")
@pytest.mark.parametrize("timeout,had_config", [(True, True), (False, True), (False, False)])
def test_failed_update_preserves_serving_receiver(tmp_path, reserved_port, timeout, had_config):
    install = tmp_path / "ClaudeConfig" / "Report26"
    install.mkdir(parents=True)
    script = install / "open.ps1"
    record = install / "report.json"
    config = install / "documents.json"
    script.write_bytes(b"old")
    record.write_text("{}")
    if had_config:
        config.write_bytes(b'{"previous":true}\r\n')
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / script.name).write_bytes(b"new")
    (stage / config.name).write_bytes(b"{}")
    updater = stage / "update.ps1"
    shutil.copyfile(UPDATER, updater)
    exe = tmp_path / r"Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    exe.write_text("""#!/usr/bin/env python3
import os, socket, sys
from pathlib import Path
script = Path(os.environ['SCRIPT'])
version = script.read_bytes()
with socket.socket() as server:
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(('127.0.0.1', int(os.environ['TEST_PORT'])))
    server.listen()
    server.settimeout(12)
    print('Windows report link is ready: original' if version == b'old' else 'activation failed', flush=True)
    conn, _ = server.accept()
    with conn:
        conn.sendall(version)
""")
    exe.chmod(0o700)
    harness = tmp_path / "run.ps1"
    harness.write_text(WINDOWS_STUBS + r"""
$info = [Diagnostics.ProcessStartInfo]::new($env:EXE)
$info.UseShellExecute = $false
$info.RedirectStandardOutput = $true
$original = [Diagnostics.Process]::Start($info)
if ($original.StandardOutput.ReadLine() -notlike '*ready*') { throw 'fixture failed' }
function Get-Process($Id, $ErrorAction) {
    $stub = [pscustomobject]@{Path=$env:EXE; Handle=$original.Handle}
    $stub | Add-Member ScriptProperty HasExited { $original.HasExited }
    $stub | Add-Member ScriptMethod Kill { if ($env:TIMEOUT_CASE -ne 'yes') { $original.Kill() } }
    $stub | Add-Member ScriptMethod WaitForExit { param($ms)
        if ($env:TIMEOUT_CASE -eq 'yes') { return $false }
        return $original.WaitForExit($ms)
    }
    $stub
}
function Get-CimInstance($ClassName, $Filter) {
    [pscustomobject]@{CommandLine=('-File "{0}" -Record "{1}"' -f $env:SCRIPT, $env:RECORD)}
}
try { & $args[0] }
catch { Write-Output $_.Exception.Message; exit 1 }
""")
    with (tmp_path / "update.log").open("w") as log:
        result = subprocess.run(
            ["pwsh", "-NoProfile", "-File", str(harness), str(updater)],
            env=dict(os.environ, LOCALAPPDATA=str(tmp_path), SystemRoot=str(tmp_path / "Windows"),
                     TEST_PORT=str(reserved_port), SCRIPT=str(script), RECORD=str(record), EXE=str(exe),
                     TIMEOUT_CASE="yes" if timeout else "no"),
            stdout=log, stderr=log, timeout=20,
        )
    output = (tmp_path / "update.log").read_text()
    assert result.returncode == 1, output
    assert ("termination timed out" if timeout else "did not report readiness") in output
    assert "Recovery failed" not in output
    assert script.read_bytes() == b"old"
    if had_config:
        assert config.read_bytes() == b'{"previous":true}\r\n'
    else:
        assert not config.exists()
    with socket.create_connection(("127.0.0.1", reserved_port), timeout=2) as client:
        assert client.recv(32) == b"old"
