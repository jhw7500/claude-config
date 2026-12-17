import json
import os
import socket
import subprocess
import sys
from urllib.parse import quote

import pytest


START = b"<!-- claude-config:file-links:START -->"
END = b"<!-- claude-config:file-links:END -->"


def file_link_block(document: bytes) -> bytes:
    assert document.count(START) == document.count(END) == 1
    return document.split(START + b"\n", 1)[1].split(END, 1)[0]


@pytest.mark.parametrize("filename", ["AGENTS.md", "AGENTS.override.md"])
def test_file_link_policy_installs_on_both_tools_without_duplicate_blocks(
    home, run_install, filename
):
    codex_dir = home / ".codex"
    codex_dir.mkdir()
    active = codex_dir / filename
    old_text = b"Operator notes\r\n"
    active.write_bytes(old_text)
    other = codex_dir / ("AGENTS.md" if filename == "AGENTS.override.md" else "AGENTS.override.md")
    other_bytes = b"Operator fallback\n" if filename == "AGENTS.override.md" else b" \n"
    other.write_bytes(other_bytes)

    result = run_install(home)
    assert result.returncode == 0, result.stderr
    helper = home / ".claude/scripts/windows-file-link.py"
    assert helper.is_file()
    installed = active.read_bytes()
    claude = (home / ".claude" / "global-guidance.md").read_bytes()
    assert installed.startswith(old_text)
    assert file_link_block(installed) == file_link_block(claude)
    assert other.read_bytes() == other_bytes

    result = run_install(home)
    assert result.returncode == 0, result.stderr
    assert active.read_bytes() == installed
    assert other.read_bytes() == other_bytes


def test_installed_helper_reads_host_mapping_across_processes(home, run_install):
    result = run_install(home)
    assert result.returncode == 0, result.stderr
    helper = home / ".claude/scripts/windows-file-link.py"
    config = home / ".config/claude-config/windows-file-links.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({socket.gethostname(): {"ssh_alias": "build.example.invalid"}}))
    source = home / "편집 파일(1).md"
    source.touch()
    for _ in range(2):
        output = subprocess.check_output(
            [sys.executable, str(helper), "--copy", str(source)],
            env={**os.environ, "HOME": str(home)}, text=True,
        )
        assert output.strip() == f"vscode://vscode-remote/ssh-remote+build.example.invalid{quote(str(source))}:1:1#open"


def test_failed_codex_update_preserves_both_installed_guidance_files(home, run_install):
    claude = home / ".claude" / "global-guidance.md"
    codex = home / ".codex" / "AGENTS.md"
    previous = {
        claude: b"Previous Claude guidance\n",
        codex: b"Previous Codex guidance\n" + START + b"\n",
    }
    for path, data in previous.items():
        path.parent.mkdir()
        path.write_bytes(data)

    result = run_install(home)

    assert result.returncode != 0
    assert "malformed AGENTS file-links markers" in result.stderr
    assert {path: path.read_bytes() for path in previous} == previous


def test_file_link_examples_preserve_the_default_link_and_encode_windows_targets(installer):
    guidance = file_link_block(
        (installer.REPO / "claude-md" / "global-guidance.md").read_bytes()
    ).decode("utf-8")
    source = "/build/output/한 글(1).md"
    pdf = "/build/output/한 글(1).pdf"
    remote = f"vscode://vscode-remote/ssh-remote+build.example.invalid{quote(source)}:1:1#open"
    windows = f"file://files.example.invalid/build-share/{quote('한 글(1).pdf')}"
    assert f"[최종 정리본](<{source}:1>) · [VS Code로 열기]({remote})" in guidance
    assert f"[결과 PDF](<{pdf}>) · [Windows 기본 앱으로 열기]({windows})" in guidance


def test_file_link_block_rejects_overlap_with_other_managed_guidance(installer):
    original = (
        f"{installer.PR_REVIEW_START}\n{START.decode()}\n"
        f"{installer.PR_REVIEW_END}\n{END.decode()}\n"
    )
    with pytest.raises(installer.InstallError, match="AGENTS managed blocks overlap"):
        installer.merge_guidance_blocks(original)


def test_transaction_rejects_public_mode_for_settings(installer, home):
    settings = home / ".claude" / "settings.json"
    plan = installer.PlannedWrite(settings, b"{}", 0o644, True)
    with pytest.raises(installer.InstallError, match="invalid planned target"):
        installer.apply_transaction([plan])
    assert not settings.exists()
