import json
import os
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
                    "receiver_port": 8765,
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


def registered(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".config").mkdir()
    root, config = configured(tmp_path)
    document = root / "한 글(1).pdf"
    document.touch()
    return root, config, document, tmp_path / ".config/claude-config/windows-report-links"


def test_registration_needs_a_confirmed_receiver(tmp_path, monkeypatch):
    root, config, document, folder = registered(tmp_path, monkeypatch)
    report = root / "report.md"
    report.touch()
    data = json.loads(config.read_text(encoding="utf-8"))
    del data[socket.gethostname()]["receiver_port"]
    config.write_text(json.dumps(data), encoding="utf-8")

    for path in (document, report):
        result = run(path, config, "--register")
        assert (result.returncode, result.stdout) == (2, ""), path.name
        assert "receiver_port is not set" in result.stderr
        # The links that need no receiver still work.
        assert run(path, config, "--copy").returncode == 0, path.name
    assert not folder.parent.exists()


def test_registering_the_same_target_reuses_its_record(tmp_path, monkeypatch):
    root, config, document, folder = registered(tmp_path, monkeypatch)
    report = root / "report.md"
    other = root / "other.pdf"
    report.touch()
    other.touch()

    first = run(document, config, "--register")
    assert first.returncode == 0, first.stderr
    assert run(document, config, "--register").stdout == first.stdout
    assert len(list(folder.iterdir())) == 1

    position = run(report, config, "--register", "--line", "3")
    assert run(report, config, "--register", "--line", "3").stdout == position.stdout
    different = {
        first.stdout,
        position.stdout,
        run(report, config, "--register", "--line", "4").stdout,
        run(other, config, "--register").stdout,
    }
    assert len(different) == len(list(folder.iterdir())) == 4


def test_registration_reuses_only_the_oldest_well_formed_record(tmp_path, monkeypatch):
    root, config, document, folder = registered(tmp_path, monkeypatch)
    created = run(document, config, "--register").stdout.strip().rsplit("/", 1)[1]
    record = json.loads((folder / f"{created}.json").read_text())

    def write(name, data, age, mode=0o600):
        path = folder / f"{name}.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data))
        path.chmod(mode)
        os.utime(path, (age, age))
        return path

    write("0" * 16, "{broken", 1)
    write("1" * 16, {**record, "id": "2" * 16}, 1)
    write("3" * 16, {**record, "id": "3" * 16, "extra": True}, 1)
    write("4" * 16, {**record, "id": "4" * 16}, 1, mode=0o644)
    write("not-an-id", {**record, "id": "not-an-id"}, 1)
    target = tmp_path / "outside.json"
    target.write_text(json.dumps({**record, "id": "5" * 16}))
    target.chmod(0o600)
    os.utime(target, (1, 1))
    (folder / ("5" * 16 + ".json")).symlink_to(target)
    assert run(document, config, "--register").stdout.strip().endswith(created)

    write("6" * 16, {**record, "id": "6" * 16}, 100)
    write("7" * 16, {**record, "id": "7" * 16}, 50)
    assert run(document, config, "--register").stdout.strip().endswith("7" * 16)


def test_registration_does_not_reuse_a_record_with_a_second_hard_link(tmp_path, monkeypatch):
    _, config, document, folder = registered(tmp_path, monkeypatch)
    interrupted = run(document, config, "--register").stdout
    record = folder / f"{interrupted.strip().rsplit('/', 1)[1]}.json"
    # A process killed between os.link() and the removal of its temporary file leaves this.
    os.link(record, folder / "tmpleftover")

    replacement = run(document, config, "--register")
    assert replacement.returncode == 0, replacement.stderr
    assert replacement.stdout != interrupted
    assert run(document, config, "--register").stdout == replacement.stdout
    assert len(list(folder.glob("*.json"))) == 2


def test_registration_ignores_records_the_receiver_would_reject(tmp_path, monkeypatch):
    root, config, _, folder = registered(tmp_path, monkeypatch)
    report = root / "report.md"
    report.touch()
    created = run(report, config, "--register").stdout.strip().rsplit("/", 1)[1]
    record = json.loads((folder / f"{created}.json").read_text())
    # 1.0 and true equal 1 in Python, but the receiver accepts only an integer.
    rejected = {
        "1" * 16: json.dumps({**record, "id": "1" * 16, "line": 1.0}),
        "2" * 16: json.dumps({**record, "id": "2" * 16, "column": True}),
        "3" * 16: "[" * 100_000,
    }
    for name, text in rejected.items():
        path = folder / f"{name}.json"
        path.write_text(text)
        path.chmod(0o600)
        os.utime(path, (1, 1))
    again = run(report, config, "--register")
    assert again.returncode == 0, again.stderr[-300:]
    assert again.stdout.strip().endswith(created)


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
