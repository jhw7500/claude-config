import json
import stat
import re
import socket
from pathlib import Path
import subprocess
import sys


SCRIPT = Path(__file__).parents[1] / "scripts" / "windows-file-link.py"


def configured(tmp_path):
    root = tmp_path / "mapped root"
    root.mkdir()
    config = tmp_path / "links.json"
    config.write_text(
        json.dumps(
            {
                socket.gethostname(): {
                    "ssh_alias": "build.example.invalid",
                    "smb_root": str(root),
                    "smb_host": "files.example.invalid",
                    "smb_share": "build-share",
                }
            }
        ),
        encoding="utf-8",
    )
    return root, config


def run(path, config, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(path), "--config", str(config), *args],
        capture_output=True,
        text=True,
    )


def test_document_link_has_a_short_osc8_label_and_encoded_file_uri(tmp_path):
    root, config = configured(tmp_path)
    document = root / "한 글(1).pdf"
    document.write_bytes(b"pdf")
    result = run(document, config)
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "\x1b]8;;file://files.example.invalid/build-share/"
        "%ED%95%9C%20%EA%B8%80%281%29.pdf\x1b\\Windows 기본 앱으로 열기\x1b]8;;\x1b\\\n"
    )
    assert str(document) not in result.stdout


def test_copy_document_target_is_a_unc_path(tmp_path):
    root, config = configured(tmp_path)
    document = root / "reports" / "release notes.docx"
    document.parent.mkdir()
    document.write_bytes(b"doc")
    result = run(document, config, "--copy")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "\\\\files.example.invalid\\build-share\\reports\\release notes.docx\n"


def test_editable_file_targets_remote_ssh_line_and_column(tmp_path):
    root, config = configured(tmp_path)
    source = root / "소스 코드.py"
    source.write_text("pass\n", encoding="utf-8")
    result = run(source, config, "--line", "12", "--column", "7", "--copy")
    assert result.returncode == 0, result.stderr
    expected_root = root.as_posix().replace(" ", "%20")
    assert result.stdout == (
        "vscode://vscode-remote/ssh-remote+build.example.invalid"
        f"{expected_root}/%EC%86%8C%EC%8A%A4%20%EC%BD%94%EB%93%9C.py:12:7" + "#open\n"
    )


def test_rejects_an_unmapped_host(tmp_path):
    target = tmp_path / "file.txt"
    target.write_text("x", encoding="utf-8")
    config = tmp_path / "links.json"
    config.write_text("{}", encoding="utf-8")
    result = run(target, config)
    assert result.returncode == 2
    assert "no valid mapping for host" in result.stderr
    assert result.stdout == ""


def test_rejects_a_file_outside_the_mapped_root(tmp_path):
    root, config = configured(tmp_path)
    outside = tmp_path / "outside.pdf"
    outside.write_text("x", encoding="utf-8")
    result = run(outside, config)
    assert root.exists()
    assert result.returncode == 2
    assert "outside the mapped SMB root" in result.stderr


def test_ssh_only_mapping_edits_a_file_outside_any_smb_root(tmp_path):
    target = tmp_path / "elsewhere" / "file.py"
    target.parent.mkdir()
    target.write_text("x\n", encoding="utf-8")
    config = tmp_path / "links.json"
    config.write_text(
        json.dumps({socket.gethostname(): {"ssh_alias": "editor@build.example.invalid"}}),
        encoding="utf-8",
    )
    result = run(target, config, "--copy")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("vscode://vscode-remote/ssh-remote+editor@build.example.invalid/")


def test_smb_only_mapping_opens_a_document(tmp_path):
    root, config = configured(tmp_path)
    document = root / "manual.pdf"
    document.write_bytes(b"pdf")
    data = json.loads(config.read_text(encoding="utf-8"))
    del data[socket.gethostname()]["ssh_alias"]
    config.write_text(json.dumps(data), encoding="utf-8")
    result = run(document, config, "--copy")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "\\\\files.example.invalid\\build-share\\manual.pdf\n"


def test_rejects_relative_and_missing_paths(tmp_path):
    _, config = configured(tmp_path)
    relative = run(Path("relative.txt"), config)
    missing = run(tmp_path / "missing.txt", config)
    assert relative.returncode == 2 and "path must be absolute" in relative.stderr
    assert missing.returncode == 2 and "cannot resolve path" in missing.stderr


def test_rejects_invalid_mapping_fields(tmp_path):
    root, config = configured(tmp_path)
    target = root / "file.txt"
    target.write_text("x", encoding="utf-8")
    config.write_text(
        json.dumps(
            {
                socket.gethostname(): {
                    "ssh_alias": "build.example.invalid",
                    "smb_root": str(root),
                    "smb_host": "files.example.invalid",
                    "smb_share": "bad/share",
                }
            }
        ),
        encoding="utf-8",
    )
    result = run(target, config)
    assert result.returncode == 2
    assert "invalid SMB share" in result.stderr


def test_rejects_dot_share_and_unc_path_characters(tmp_path):
    root, config = configured(tmp_path)
    document = root / "bad\\name.pdf"
    document.write_bytes(b"pdf")
    data = json.loads(config.read_text(encoding="utf-8"))
    data[socket.gethostname()]["smb_share"] = ".."
    config.write_text(json.dumps(data), encoding="utf-8")
    dot_share = run(document, config)
    assert dot_share.returncode == 2 and "invalid SMB share" in dot_share.stderr

    data[socket.gethostname()]["smb_share"] = "build-share"
    config.write_text(json.dumps(data), encoding="utf-8")
    bad_path = run(document, config)
    assert bad_path.returncode == 2
    assert "invalid in a UNC path" in bad_path.stderr


def test_rejects_control_characters_in_share_and_unc_path(tmp_path):
    root, config = configured(tmp_path)
    document = root / "bad\nname.pdf"
    document.write_bytes(b"pdf")
    data = json.loads(config.read_text(encoding="utf-8"))
    data[socket.gethostname()]["smb_share"] = "bad\tshare"
    config.write_text(json.dumps(data), encoding="utf-8")
    bad_share = run(document, config)
    assert bad_share.returncode == 2 and "invalid SMB share" in bad_share.stderr

    data[socket.gethostname()]["smb_share"] = "build-share"
    config.write_text(json.dumps(data), encoding="utf-8")
    bad_path = run(document, config)
    assert bad_path.returncode == 2
    assert "invalid in a UNC path" in bad_path.stderr

def test_register_private_markdown_report(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".config").mkdir()
    root, config = configured(tmp_path)
    p = root / "검토 자료(1).md"
    p.touch()
    result = run(p, config, "--register", "--line", "3", "--column", "2")
    assert result.returncode == 0, result.stderr
    match = re.fullmatch(r"http://127[.]0[.]0[.]1:8765/r/([a-f0-9]{16})", result.stdout.strip())
    assert match
    folder = tmp_path / ".config/claude-config/windows-report-links"
    record = folder / (match.group(1) + ".json")
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert json.loads(record.read_text()) == {
        "id": match.group(1), "ssh_alias": "build.example.invalid", "path": str(p),
        "line": 3, "column": 2,
    }
    unsupported = root / "test.txt"
    unsupported.touch()
    assert run(unsupported, config, "--register").returncode == 2
    assert run(p, config, "--register", "--copy").returncode == 2
    folder.chmod(0o755)
    assert run(p, config, "--register").returncode == 2
    assert list(folder.iterdir()) == [record]


def test_register_windows_documents_with_unc_record(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".config").mkdir()
    root, config = configured(tmp_path)

    data = json.loads(config.read_text())
    data[socket.gethostname()]["receiver_port"] = 8766
    config.write_text(json.dumps(data))
    for suffix in (".pdf", ".doc", ".docx", ".ppt", ".pptx"):
        document = root / "release docs" / f"한 글(1){suffix}"
        document.parent.mkdir(exist_ok=True)
        document.touch()
        result = run(document, config, "--register")
        assert result.returncode == 0, result.stderr
        assert result.stdout.startswith("http://127.0.0.1:8766/r/")
        record_id = result.stdout.strip().rsplit("/", 1)[1]
        record = tmp_path / ".config/claude-config/windows-report-links" / f"{record_id}.json"
        assert json.loads(record.read_text()) == {
            "id": record_id,
            "unc_path": f"\\\\files.example.invalid\\build-share\\release docs\\한 글(1){suffix}",
        }


def test_document_registration_rejects_unsafe_windows_components(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".config").mkdir()
    root, config = configured(tmp_path)

    for filename in ("CON.pdf", "aux.notes.pdf", "COM1.pdf", "LPT¹.pdf"):
        document = root / filename
        document.touch()
        result = run(document, config, "--register")
        assert result.returncode == 2, filename

    for directory in ("trailing ", "trailing."):
        document = root / directory / "document.pdf"
        document.parent.mkdir()
        document.touch()
        result = run(document, config, "--register")
        assert result.returncode == 2, directory

    outside = tmp_path / "outside.pdf"
    outside.touch()
    assert run(outside, config, "--register").returncode == 2

    document = root / "document.pdf"
    document.touch()
    data = json.loads(config.read_text(encoding="utf-8"))
    del data[socket.gethostname()]["smb_root"]
    del data[socket.gethostname()]["smb_host"]
    del data[socket.gethostname()]["smb_share"]
    config.write_text(json.dumps(data), encoding="utf-8")
    assert run(document, config, "--register").returncode == 2


def test_document_registration_rejects_reserved_share(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".config").mkdir()
    root, config = configured(tmp_path)
    document = root / "document.pdf"
    document.touch()
    data = json.loads(config.read_text(encoding="utf-8"))
    data[socket.gethostname()]["smb_share"] = "CON"
    config.write_text(json.dumps(data), encoding="utf-8")

    result = run(document, config, "--register")
    assert result.returncode == 2
    assert "reserved Windows device name" in result.stderr
