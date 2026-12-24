"""Exercise the real loopback receiver with a stand-in for the Windows editor."""
import errno
import http.client
import json
import os
from pathlib import Path
import selectors
import shutil
import socket
import subprocess
import time

import pytest


RECEIVER = Path(__file__).resolve().parents[1] / "scripts/windows-report-link.ps1"


def browser_request(port, method, path, headers):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request(method, path, headers=headers)
        return conn.getresponse().status
    finally:
        conn.close()


def wait_for_receiver(proc, port):
    expected = f"Windows report link is ready: http://127.0.0.1:{port}/r/".encode()
    output = bytearray()
    deadline = time.monotonic() + 30
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        while selector.select(max(0, deadline - time.monotonic())):
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                break
            output.extend(chunk)
            if expected in output:
                return
            if time.monotonic() >= deadline:
                break
    pytest.fail(f"receiver did not announce readiness (exit={proc.poll()}): {output.decode(errors='replace')}")


NAVIGATION_HEADERS = {
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}


def test_reserved_port_refuses_a_plain_bind_and_admits_the_receiver(reserved_port):
    with socket.socket() as other:
        with pytest.raises(OSError) as refused:
            other.bind(("127.0.0.1", reserved_port))
        assert refused.value.errno == errno.EADDRINUSE
    with socket.socket() as receiver:
        receiver.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        receiver.bind(("127.0.0.1", reserved_port))
        receiver.listen()


@pytest.mark.skipif(os.name != "posix" or not shutil.which("pwsh"), reason="requires POSIX and pwsh")
def test_only_registered_report_opens_on_navigation(tmp_path, reserved_port):
    record = {
        "id": "1020304050607080", "ssh_alias": "build.example.invalid",
        "path": "/work/테스트 문서(1).md", "line": 12, "column": 3,
    }
    approved = tmp_path / "record.json"
    approved.write_text(json.dumps(record), encoding="utf-8")
    marker = tmp_path / "arguments.json"
    editor = tmp_path / "Code.exe"
    editor.write_text(
        "#!/usr/bin/env python3\nimport json, os, sys\nfrom pathlib import Path\n"
        "Path(os.environ['EDITOR_MARKER']).write_text(json.dumps(sys.argv[1:]))\n"
    )
    editor.chmod(0o700)
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"], EDITOR_MARKER=str(marker))
    port = reserved_port
    proc = subprocess.Popen(["pwsh", "-NoProfile", "-File", str(RECEIVER), "-Record", str(approved), "-ListenPort", str(port)],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    endpoint = "/r/" + record["id"]
    try:
        wait_for_receiver(proc, port)
        assert browser_request(port, "HEAD", endpoint, NAVIGATION_HEADERS) >= 400
        assert browser_request(port, "GET", endpoint, {}) >= 400
        assert browser_request(port, "GET", "/r/0000000000000000", NAVIGATION_HEADERS) >= 400
        assert browser_request(
            port, "GET", endpoint, {**NAVIGATION_HEADERS, "Host": "example.invalid"}
        ) >= 400
        assert not marker.exists()
        assert 200 <= browser_request(port, "GET", endpoint, NAVIGATION_HEADERS) < 300
        for _ in range(100):
            if marker.exists():
                break
            time.sleep(0.02)
        assert json.loads(marker.read_text()) == [
            "--remote", "ssh-remote+build.example.invalid", "--goto", "/work/테스트 문서(1).md:12:3"
        ]
    finally:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.mark.skipif(os.name != "posix" or not shutil.which("pwsh"), reason="requires POSIX and pwsh")
def test_registered_documents_open_without_restarting_receiver(tmp_path, reserved_port):
    approved = tmp_path / "report.json"
    approved.write_text(json.dumps({
        "id": "1020304050607080", "ssh_alias": "build.example.invalid",
        "path": "/work/report.md", "line": 1, "column": 1,
    }), encoding="utf-8")
    registry = tmp_path / "documents"
    registry.mkdir()
    share = r"\\files.example.invalid\share"
    startup_documents = {
        "1111111111111111": share + r"\release\specification.pdf",
        "2222222222222222": share + r"\release\specification.docx",
    }
    live_document = {
        "3333333333333333": share + r"\release\presentation.pptx",
    }
    for record_id, unc_path in startup_documents.items():
        (registry / f"{record_id}.json").write_text(
            json.dumps({"id": record_id, "unc_path": unc_path}), encoding="utf-8"
        )
    invalid = {
        "4444444444444444": {"id": "5555555555555555", "unc_path": share + r"\wrong.pdf"},
        "6666666666666666": {
            "id": "6666666666666666", "unc_path": r"\\evil.invalid\share\outside.pdf",
        },
        "7777777777777777": {
            "id": "7777777777777777", "unc_path": share + r"\..\secret.pdf",
        },
        "8888888888888888": {"id": "8888888888888888", "unc_path": share + r"\CON.pdf"},
        "9999999999999999": {
            "id": "9999999999999999", "unc_path": share + r"\payload.pdf:stream",
        },
    }
    for record_id, value in invalid.items():
        (registry / f"{record_id}.json").write_text(json.dumps(value), encoding="utf-8")
    config = approved.with_name("documents.json")
    config.write_text(
        json.dumps({"registry": str(registry), "share": share}), encoding="utf-8"
    )

    marker = tmp_path / "opened.txt"
    editor = tmp_path / "Code.exe"
    editor.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    editor.chmod(0o700)
    wrapper = tmp_path / "receiver-wrapper.ps1"
    wrapper.write_text(
        "param($Receiver, $Record, [int] $ListenPort)\n"
        "function Get-Item { param([string] $LiteralPath, [switch] $Force)\n"
        "  if ($LiteralPath.StartsWith('\\\\')) { "
        "return [PSCustomObject]@{ PSIsContainer = $false; FullName = $LiteralPath } }\n"
        "  Microsoft.PowerShell.Management\\Get-Item @PSBoundParameters\n"
        "}\n"
        "function Invoke-Item { param([string] $LiteralPath) "
        "[IO.File]::AppendAllText($env:DOCUMENT_MARKER, $LiteralPath + [Environment]::NewLine) }\n"
        ". $Receiver -Record $Record -ListenPort $ListenPort\n",
        encoding="ascii",
    )
    port = reserved_port
    proc = subprocess.Popen([
        "pwsh", "-NoProfile", "-File", str(wrapper), "-Receiver", str(RECEIVER),
        "-Record", str(approved), "-ListenPort", str(port),
    ], env=dict(
        os.environ,
        DOCUMENT_MARKER=str(marker),
        PATH=str(tmp_path) + os.pathsep + os.environ["PATH"],
    ),
       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        wait_for_receiver(proc, port)
        for record_id in startup_documents:
            assert 200 <= browser_request(
                port, "GET", "/r/" + record_id, NAVIGATION_HEADERS
            ) < 300
        for record_id, unc_path in live_document.items():
            (registry / f"{record_id}.json").write_text(
                json.dumps({"id": record_id, "unc_path": unc_path}), encoding="utf-8"
            )
            assert 200 <= browser_request(
                port, "GET", "/r/" + record_id, NAVIGATION_HEADERS
            ) < 300
        opened_documents = list(startup_documents.values()) + list(live_document.values())
        assert marker.read_text(encoding="utf-8").splitlines() == opened_documents

        for record_id in invalid:
            assert browser_request(
                port, "GET", "/r/" + record_id, NAVIGATION_HEADERS
            ) >= 400
        assert browser_request(
            port, "GET", "/r/not-a-valid-id", NAVIGATION_HEADERS
        ) >= 400
        assert marker.read_text(encoding="utf-8").splitlines() == opened_documents
    finally:
        proc.terminate()
        proc.wait(timeout=5)
