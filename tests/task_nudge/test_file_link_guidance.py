import json
import os
import re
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
    windows = "http://127.0.0.1:8765/r/0123456789abcdef"
    assert f"[최종 정리본](<{source}:1>) · [VS Code로 열기]({remote})" in guidance
    assert f"[결과 PDF](<{pdf}>) · [Windows에서 열기]({windows})" in guidance


# The default itself, word for word. Conditions such as "if the user wants it" cannot be
# listed, so any edit to these paragraphs must be reviewed here (#331). The second one
# is for the phone app, where neither link opens (#393).
DEFAULT_LINK_POLICY = """\
When an answer hands over a file to open (a deliverable, draft or report), put two links on one line from the first answer, without waiting for a request: the title as the usual clickable absolute-path link for the terminal, then a separate Windows link. A path in code formatting is not a link. Source locations cited in an explanation (`file:line`) need no Windows link.

In Claude Code, also send the file itself with the `SendUserFile` tool in the same turn, whatever its type, because neither link opens in the phone app, where a sent `.md` file did. Load the tool first when it is listed as deferred, and send a file again only after it has changed. If the tool reports that a file was not delivered, say so beside the links. Skip this when the session has no such tool. Never send a file that holds credentials or whose contents you have not checked for them: give the links and say that it was not sent.

Get the Windows link from the installed helper, `python3 ~/.claude/scripts/windows-file-link.py`, which checks the host mapping in `~/.config/claude-config/windows-file-links.json`. If it rejects the file, offer only the terminal link. A write or permission error is not a rejection: rerun it with the needed approval, or report the failure beside the terminal link.

| File | Claude Code | Codex CLI |
|---|---|---|
| PDF, Word, PowerPoint | `Windows에서 열기` with the loopback URL printed by `--register PATH` | same |
| Editable (`.md`, `.txt`, source) | `VS Code로 열기` with the `vscode://` URI printed by `--copy PATH --line N --column N` | terminal link only; say that no short Windows link is available |
| Anything else (Excel, images, archives) | terminal link only | same |

The loopback URL opens on the Windows PC where the operator's document receiver runs, and `--register` returns the same URL for the same target. If the host mapping sets no `receiver_port`, the receiver is not confirmed: offer only the terminal link.
"""


def test_default_link_policy_is_pinned(installer):
    guidance = file_link_block(
        (installer.REPO / "claude-md" / "global-guidance.md").read_bytes()
    ).decode("utf-8")
    assert guidance.startswith("## File links\n\n" + DEFAULT_LINK_POLICY)


# Every sentence that mentions a request. A new one must be reviewed here, because
# #306 made the Windows link conditional on a request and dropped it from answers (#331).
REVIEWED_REQUEST_SENTENCES = (
    "without waiting for a request",
    "Give the PowerShell fallback when a click fails or the user requests it",
    "open only the requested filenames",
)


def test_windows_link_does_not_wait_for_a_request(installer):
    guidance = file_link_block(
        (installer.REPO / "claude-md" / "global-guidance.md").read_bytes()
    ).decode("utf-8")
    sentences = [
        sentence
        for line in guidance.splitlines()
        for sentence in re.split(r"(?<=[.:;])\s+", line)
        if re.search(r"\b(?:request|ask)", sentence, re.IGNORECASE)
    ]
    unreviewed = [
        sentence
        for sentence in sentences
        if not any(reviewed in sentence for reviewed in REVIEWED_REQUEST_SENTENCES)
    ]
    assert unreviewed == []
    assert any("from the first answer, without waiting for a request" in s for s in sentences)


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
