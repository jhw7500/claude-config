#!/usr/bin/env python3
"""Print a short Windows file link for a path on a mapped SSH host."""

import argparse
from collections.abc import Mapping
import json
import os
import secrets
import stat
import tempfile
from pathlib import Path
import re
import socket
import sys
from urllib.parse import quote

DEFAULT_CONFIG = Path("~/.config/claude-config/windows-file-links.json")
WINDOWS_DOCUMENT_SUFFIXES = {".doc", ".docx", ".pdf", ".ppt", ".pptx"}
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
WINDOWS_COMPONENT = re.compile(r'[^\\/:*?"<>|\x00-\x1f\x7f-\x9f]+')
RECORD_ID = re.compile(r"[0-9a-f]{16}")
WINDOWS_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"}
WINDOWS_RESERVED_NAMES.update(f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "123456789")
WINDOWS_RESERVED_NAMES.update(f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "¹²³")


class LinkError(Exception):
    pass


def _mapping(config_path: Path, hostname: str) -> dict[str, str]:
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise LinkError(f"cannot read mapping config {config_path}: {error}") from None
    mapping = config.get(hostname) if isinstance(config, dict) else None
    allowed = {"ssh_alias", "smb_root", "smb_host", "smb_share", "receiver_port"}
    smb_fields = {"smb_root", "smb_host", "smb_share"}
    if not isinstance(mapping, dict) or not mapping or not set(mapping) <= allowed:
        raise LinkError(f"no valid mapping for host {hostname!r}")
    if "receiver_port" in mapping:
        port = mapping["receiver_port"]
        if type(port) is not int or not 1024 <= port <= 65535:
            raise LinkError("receiver_port must be an integer between 1024 and 65535")
        mapping = {**mapping, "receiver_port": str(port)}
    if not all(isinstance(value, str) and value for value in mapping.values()):
        raise LinkError(f"mapping for host {hostname!r} has an empty field")
    has_any_smb_field = bool(smb_fields & set(mapping))
    has_all_smb_fields = smb_fields <= set(mapping)
    if has_any_smb_field != has_all_smb_fields:
        raise LinkError(f"mapping for host {hostname!r} has incomplete SMB fields")
    ssh_parts = mapping["ssh_alias"].split("@", 1) if "ssh_alias" in mapping else []
    if not all(SAFE_NAME.fullmatch(part) for part in ssh_parts):
        raise LinkError(f"mapping for host {hostname!r} has an invalid SSH target")
    if "smb_host" in mapping and not SAFE_NAME.fullmatch(mapping["smb_host"]):
        raise LinkError(f"mapping for host {hostname!r} has an invalid host name")
    if "smb_share" in mapping and (
        mapping["smb_share"] in {".", ".."}
        or not WINDOWS_COMPONENT.fullmatch(mapping["smb_share"])
    ):
        raise LinkError(f"mapping for host {hostname!r} has an invalid SMB share")
    if "smb_root" in mapping and not Path(mapping["smb_root"]).is_absolute():
        raise LinkError(f"mapping for host {hostname!r} has a relative smb_root")
    return mapping


def _existing_file(path: Path) -> Path:
    if not path.is_absolute():
        raise LinkError("path must be absolute")
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise LinkError(f"cannot resolve path: {error}") from None
    if not resolved.is_file():
        raise LinkError("path must name an existing file")
    return resolved


def _smb_relative(path: Path, root: Path) -> Path:
    try:
        relative = path.relative_to(root.resolve(strict=True))
    except (OSError, ValueError):
        raise LinkError("path is outside the mapped SMB root") from None
    if any(not WINDOWS_COMPONENT.fullmatch(part) for part in relative.parts):
        raise LinkError("path contains a character that is invalid in a UNC path")
    return relative


def _uri_path(path: Path) -> str:
    return "/".join(quote(part, safe="") for part in path.parts)


def _validate_windows_path(relative: Path) -> None:
    for component in relative.parts:
        if component.endswith((" ", ".")):
            raise LinkError("path contains a component ending in a space or dot")
        stem = component.split(".", 1)[0].upper()
        if stem in WINDOWS_RESERVED_NAMES:
            raise LinkError("path contains a reserved Windows device name")


def targets(path: Path, mapping: dict[str, str], line: int, column: int) -> tuple[str, str, str]:
    if path.suffix.lower() in WINDOWS_DOCUMENT_SUFFIXES:
        if "smb_root" not in mapping:
            raise LinkError("host has no SMB mapping for this document")
        relative = _smb_relative(path, Path(mapping["smb_root"]))
        uri = (
            f"file://{mapping['smb_host']}/{quote(mapping['smb_share'], safe='')}/"
            f"{_uri_path(relative)}"
        )
        unc = (
            "\\\\" + mapping["smb_host"] + "\\" + mapping["smb_share"] + "\\"
            + str(relative).replace("/", "\\")
        )
        return uri, unc, "Windows 기본 앱으로 열기"
    if "ssh_alias" not in mapping:
        raise LinkError("host has no SSH mapping for this editable file")
    encoded_path = quote(path.as_posix(), safe="/")
    uri = (
        f"vscode://vscode-remote/ssh-remote+{mapping['ssh_alias']}"
        f"{encoded_path}:{line}:{column}" + "#open"
    )
    return uri, uri, "VS Code로 열기"


def _registered_id(directory: Path, record_data: Mapping[str, str | int]) -> str | None:
    """Return the oldest private record that already names this exact target."""
    matches = []
    for path in directory.glob("*.json"):
        try:
            info = path.lstat()
            # The receiver checks for links, and an interrupted registration leaves a second hard link.
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        # Compare JSON text: 1 == 1.0 == True in Python, but the receiver accepts only integers.
        expected = json.dumps({"id": path.stem, **record_data}, sort_keys=True)
        if RECORD_ID.fullmatch(path.stem) and json.dumps(record, sort_keys=True) == expected:
            matches.append((info.st_mtime_ns, path.stem))
    return min(matches)[1] if matches else None


def register_report(path: Path, mapping: dict[str, str], line: int, column: int) -> str:
    if "receiver_port" not in mapping:
        raise LinkError("receiver_port is not set, so no Windows receiver is confirmed for this host")
    suffix = path.suffix.lower()
    if suffix == ".md":
        if "ssh_alias" not in mapping:
            raise LinkError("Markdown registration requires a verified SSH mapping")
        if max(line, column) > 2**31 - 1 or any(ord(c) < 32 or ord(c) == 127 for c in str(path)):
            raise LinkError("report path or position is unsupported by the Windows receiver")
        record_data = {
            "ssh_alias": mapping["ssh_alias"],
            "path": str(path),
            "line": line,
            "column": column,
        }
    elif suffix in WINDOWS_DOCUMENT_SUFFIXES:
        if "smb_root" not in mapping:
            raise LinkError("document registration requires a verified SMB mapping")
        _validate_windows_path(Path(mapping["smb_share"]))
        relative = _smb_relative(path, Path(mapping["smb_root"]))
        _validate_windows_path(relative)
        _, unc_path, _ = targets(path, mapping, line, column)
        record_data = {"unc_path": unc_path}
    else:
        raise LinkError("registration requires a Markdown report or supported Windows document")
    directory = DEFAULT_CONFIG.expanduser().parent / "windows-report-links"
    for folder in (directory.parent, directory):
        folder.mkdir(mode=0o700, exist_ok=True)
        info = folder.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise LinkError(f"expected a private, user-owned directory: {folder}")
    link = f"http://127.0.0.1:{mapping['receiver_port']}/r/"
    existing = _registered_id(directory, record_data)
    if existing:
        return link + existing
    record_id = secrets.token_hex(8)
    record = {"id": record_id, **record_data}
    with tempfile.NamedTemporaryFile(dir=directory, mode="w", encoding="utf-8") as temporary:
        os.fchmod(temporary.fileno(), 0o600)
        json.dump(record, temporary, ensure_ascii=False)
        temporary.flush()
        os.link(temporary.name, directory / f"{record_id}.json")
    return link + record_id


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--line", type=positive, default=1)
    parser.add_argument("--column", type=positive, default=1)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--register", action="store_true", help="register one Markdown report for the Windows receiver")
    output.add_argument("--copy", action="store_true", help="print a copyable target instead of an OSC 8 link")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG.expanduser(), help=argparse.SUPPRESS)
    arguments = parser.parse_args(argv)
    try:
        mapping = _mapping(arguments.config, socket.gethostname())
        path = _existing_file(arguments.path)
        if arguments.register:
            print(register_report(path, mapping, arguments.line, arguments.column))
            return 0
        uri, copy_target, label = targets(path, mapping, arguments.line, arguments.column)
    except (LinkError, OSError) as error:
        print(f"windows-file-link: {error}", file=sys.stderr)
        return 2
    print(copy_target if arguments.copy else f"\033]8;;{uri}\033\\{label}\033]8;;\033\\")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
