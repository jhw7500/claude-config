"""Exercise free and busy ports with a persistent stale Windows listener snapshot."""
from pathlib import Path
import os
import shutil
import socket
import subprocess

import pytest


UPDATER = Path(__file__).resolve().parents[1] / "scripts/update-windows-report-documents.ps1"


@pytest.mark.skipif(os.name != "posix" or not shutil.which("pwsh"), reason="requires POSIX and pwsh")
@pytest.mark.parametrize("busy", [False, True])
def test_update_with_persistent_stale_pid(tmp_path, busy):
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
        "s = socket.socket()\ns.bind(('127.0.0.1', int(os.environ['TEST_PORT'])))\ns.listen()\n"
        "print('Windows report link is ready: test receiver', flush=True)\ntime.sleep(0.5)\n"
    )
    fake_windows.chmod(0o700)
    harness = tmp_path / "run.ps1"
    harness.write_text(r"""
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
& $args[0]
""", encoding="utf-8")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        if busy:
            listener.listen()
        else:
            listener.close()
        updater = stage / "update.ps1"
        shutil.copyfile(UPDATER, updater)
        result = subprocess.run(
            ["pwsh", "-NoProfile", "-File", str(harness), str(updater)],
            env=dict(os.environ, LOCALAPPDATA=str(tmp_path), SystemRoot=str(tmp_path / "Windows"),
                     TEST_PORT=str(port)), capture_output=True, text=True, timeout=15,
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
