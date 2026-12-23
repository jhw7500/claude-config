#!/usr/bin/python3 -I
"""Secure-store-only supervisor for the Project Control CLI."""

from __future__ import annotations

import base64
import errno
import grp
import hmac
import json
import math
import os
import pwd
import re
import selectors
import signal
import stat
import subprocess
import sys
import termios
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping, Sequence
from urllib.parse import quote_from_bytes, quote_plus


MAX_CONFIG_BYTES = 16 * 1024
MAX_PROVIDER_OUTPUT_BYTES = 64 * 1024
MAX_CONTROL_OUTPUT_BYTES = 12 * 1024
MAX_PROJECT_REGISTER_PAGE_BYTES = 4096
MAX_SECRET_BYTES = 16 * 1024
MAX_SAFE_INTEGER = (1 << 53) - 1
PROVIDER_TIMEOUT_SECONDS = 15.0
UNLOCK_TIMEOUT_SECONDS = 120.0
CONTROL_TIMEOUT_SECONDS = 600.0
TRUSTED_PATH = "/usr/local/bin:/usr/bin:/bin"
SAFE_KEYRING_BACKEND = "keyring.backends.SecretService.Keyring"
DBUS_UNIQUE_NAME_RE = re.compile(r"^:[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+$")
TASK_ID_RE = re.compile(r"^tsk-[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
CLAIM_ID_RE = re.compile(r"^clm-[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
PROJECT_ID_RE = re.compile(r"^prj-[a-z0-9][a-z0-9-]{1,62}$")
REPO_ID_RE = re.compile(r"^repo-[a-z0-9][a-z0-9-]{1,62}$")
# ECMAScript String.trim() characters used by the Project registration schema.
JS_WHITESPACE = (
    "\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
WORKTREE_REF_RE = re.compile(r"^wt-[a-z0-9][a-z0-9-]{1,120}$")
GITHUB_SLUG_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
OFFSET_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$")
ERROR_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
ERROR_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
BOARD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
HOLDER_ID_RE = re.compile(r"^hld-[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
RESERVATION_ID_RE = re.compile(r"^rsv-[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
RUNTIME_SESSION_BINDING_RE = re.compile(r"^s-[0-9a-f]{32}:[0-9a-f]{64}$")
RECOVERY_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
BOARD_SUBCOMMANDS = frozenset({"status", "acquire", "with"})
HANDOFF_SECTION_NAMES = frozenset(
    {
        "Progress Since Last Checkpoint",
        "Git State",
        "Validation Performed",
        "Failures and Uncertainty",
        "Session-Local Next Step",
        "Related ADR and Evidence",
    }
)
CONTROL_CONFIG_NAMES = frozenset(
    {
        "JHW_REGISTRY_DIR",
        "JHW_REGISTRY_REMOTE",
        "JHW_REGISTRY_BRANCH",
        "JHW_WORKTREE_ROOT",
        "JHW_CONTROL_STATE_DIR",
        "JHW_BUILD_HOST",
        "JHW_GITHUB_OWNER",
        "JHW_PROJECT_NUMBER",
        "JHW_REGISTRY_REPOSITORY",
        "JHW_PREFLIGHT_PROJECT_ITEM_ID",
        "JHW_PREFLIGHT_REGISTRY_ISSUE_NUMBER",
    }
)
ASSIGNMENT_RE = re.compile(
    r"^[ \t]*(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)[ \t]*=(.*)$"
)
UNSAFE_VALUE_CHARACTERS = frozenset("$`'\"\\;&|<>()")


class LauncherError(RuntimeError):
    """A path-free stable launcher failure."""

    def __init__(self, code: str, *, action: str | None = None, returncode: int = 78) -> None:
        super().__init__(code)
        self.code = code
        self.action = action
        self.returncode = returncode


class CommandTimeout(RuntimeError):
    """A child exceeded its fixed deadline."""


class CommandOutputTooLarge(RuntimeError):
    """A child exceeded its fixed capture budget."""


class CommandStartFailed(RuntimeError):
    """A fixed child executable could not be started."""


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""


@dataclass(frozen=True)
class ProgramResult:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""


@dataclass(frozen=True)
class HostTools:
    python: str
    gh: str
    node: str
    control: str


@dataclass(frozen=True)
class Credentials:
    project: str
    repository: str
    notion: str


def _json_bytes(value: object) -> bytes:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    )
    return (encoded + "\n").encode()


def _error_result(error: LauncherError) -> ProgramResult:
    body: dict[str, object] = {"error": {"code": error.code}}
    if error.action is not None:
        body["error"]["action"] = error.action  # type: ignore[index]
    return ProgramResult(error.returncode, stderr=_json_bytes(body))


def parse_control_config(payload: bytes) -> dict[str, str]:
    """Parse an exact, data-only set of host coordinates."""

    if len(payload) > MAX_CONFIG_BYTES:
        raise LauncherError("CONFIG_UNSAFE")
    if b"\0" in payload:
        raise LauncherError("CONFIG_INVALID")
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        raise LauncherError("CONFIG_INVALID") from None

    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        match = ASSIGNMENT_RE.fullmatch(raw_line)
        if match is None:
            raise LauncherError("CONFIG_INVALID")
        name, value = match.groups()
        if name not in CONTROL_CONFIG_NAMES or name in values:
            raise LauncherError("CONFIG_INVALID")
        if not value or value != value.strip():
            raise LauncherError("CONFIG_INVALID")
        if any(character in UNSAFE_VALUE_CHARACTERS for character in value):
            raise LauncherError("CONFIG_INVALID")
        if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
            raise LauncherError("CONFIG_INVALID")
        values[name] = value

    if values.keys() != CONTROL_CONFIG_NAMES:
        raise LauncherError("CONFIG_INVALID")
    return values


def read_control_config(path: str | os.PathLike[str], *, uid: int | None = None) -> dict[str, str]:
    """Open, validate, and read the config without reopening its directory entry."""

    flags = os.O_RDONLY | os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    try:
        descriptor = os.open(os.fspath(path), flags)
    except (OSError, TypeError):
        raise LauncherError("CONFIG_UNSAFE") from None

    try:
        metadata = os.fstat(descriptor)
        expected_uid = os.getuid() if uid is None else uid
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != expected_uid
            or stat.S_IMODE(metadata.st_mode) != 0o600
            or metadata.st_nlink != 1
            or metadata.st_size > MAX_CONFIG_BYTES
        ):
            raise LauncherError("CONFIG_UNSAFE")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, min(65536, MAX_CONFIG_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_CONFIG_BYTES:
                raise LauncherError("CONFIG_UNSAFE")
        return parse_control_config(b"".join(chunks))
    except LauncherError:
        raise
    except OSError:
        raise LauncherError("CONFIG_UNSAFE") from None
    finally:
        os.close(descriptor)


TASK_SUBCOMMANDS = (
    "start",
    "child-start",
    "contract",
    "completion-ready",
    "promote",
    "status",
    "handoff",
    "finish",
    "recover",
    "assert-owner",
)
TASK_SUBCOMMAND_SET = frozenset(TASK_SUBCOMMANDS)
MUTATING_TASK_SUBCOMMANDS = frozenset({
    "start", "child-start", "contract", "completion-ready", "promote", "finish",
})

CONTRACT = {
    "commands": [
        "unlock",
        "preflight",
        "portfolio status",
        *(f"task {subcommand}" for subcommand in TASK_SUBCOMMANDS),
        "board status",
        "board acquire",
        "board with",
        "repository register",
        "project register",
    ],
    "credential_policy": "secure-store-only",
    "name": "jhw-control-host",
    "version": 7,
}


KEYRING_HELPER = """\
import json
import sys

try:
    import keyring
    import secretstorage
    from keyring.backends.SecretService import Keyring as SecretServiceKeyring
    from keyring.errors import KeyringLocked
except ImportError:
    raise SystemExit(20)

try:
    backend = keyring.get_keyring()
    if type(backend) is not SecretServiceKeyring:
        raise SystemExit(23)
    project = backend.get_password("jhw-control", "GH_PROJECT_TOKEN")
    notion = backend.get_password("jhw-control", "NOTION_API_KEY")
except KeyringLocked:
    raise SystemExit(21)
except BaseException:
    raise SystemExit(23)

sys.stdout.write(json.dumps({"backend": "keyring.backends.SecretService.Keyring", "project": project, "notion": notion}))
"""


UNLOCK_HELPER = """\
import json
import os
import sys
import termios
import xml.etree.ElementTree as ElementTree

try:
    from gi.repository import Gio, GLib
except ImportError:
    raise SystemExit(20)

SERVICE_NAME = "org.freedesktop.secrets"
SERVICE_PATH = "/org/freedesktop/secrets"
LOGIN_COLLECTION = "/org/freedesktop/secrets/collection/login"
PRIVATE_INTERFACE = "org.gnome.keyring.InternalUnsupportedGuiltRiddenInterface"
NO_AUTO_START = Gio.DBusCallFlags.NO_AUTO_START
CALL_TIMEOUT_MS = 5000


class UnlockFailure(RuntimeError):
    def __init__(self, returncode):
        super().__init__(returncode)
        self.returncode = returncode


def call(connection, destination, path, interface, method, parameters, reply_type):
    return connection.call_sync(
        destination,
        path,
        interface,
        method,
        parameters,
        GLib.VariantType.new(reply_type),
        NO_AUTO_START,
        CALL_TIMEOUT_MS,
        None,
    )


def collection_locked(connection, owner, collection):
    reply = call(
        connection,
        owner,
        collection,
        "org.freedesktop.DBus.Properties",
        "Get",
        GLib.Variant("(ss)", ("org.freedesktop.Secret.Collection", "Locked")),
        "(v)",
    )
    locked = reply.unpack()[0]
    if type(locked) is not bool:
        raise UnlockFailure(22)
    return locked


def validate_private_contract(connection, owner):
    xml_text = call(
        connection,
        owner,
        SERVICE_PATH,
        "org.freedesktop.DBus.Introspectable",
        "Introspect",
        GLib.Variant("()", ()),
        "(s)",
    ).unpack()[0]
    if not isinstance(xml_text, str) or len(xml_text.encode("utf-8")) > 131072:
        raise UnlockFailure(23)
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        raise UnlockFailure(23) from None
    interfaces = [
        value for value in root.findall("interface")
        if value.get("name") == PRIVATE_INTERFACE
    ]
    if len(interfaces) != 1:
        raise UnlockFailure(23)
    methods = [
        value for value in interfaces[0].findall("method")
        if value.get("name") == "UnlockWithMasterPassword"
    ]
    if len(methods) != 1:
        raise UnlockFailure(23)
    arguments = methods[0].findall("arg")
    inputs = [value.get("type") for value in arguments if value.get("direction", "in") == "in"]
    outputs = [value for value in arguments if value.get("direction", "in") != "in"]
    if inputs != ["o", "(oayays)"] or outputs:
        raise UnlockFailure(23)


def read_password(fd=0):
    if not os.isatty(fd):
        raise UnlockFailure(21)
    try:
        original = termios.tcgetattr(fd)
    except (OSError, termios.error):
        raise UnlockFailure(21) from None
    hidden = list(original)
    hidden[3] &= ~termios.ECHO
    password = bytearray()
    try:
        termios.tcsetattr(fd, termios.TCSAFLUSH, hidden)
        os.write(fd, b"Login keyring password: ")
        while True:
            chunk = os.read(fd, 1)
            if not chunk:
                raise UnlockFailure(25)
            if chunk in {b"\\n", b"\\r"}:
                break
            if len(password) >= 1024:
                raise UnlockFailure(21)
            password.extend(chunk)
        os.write(fd, b"\\n")
        if not password:
            raise UnlockFailure(25)
        return password
    except KeyboardInterrupt:
        raise UnlockFailure(25) from None
    except BaseException:
        for index in range(len(password)):
            password[index] = 0
        raise
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSAFLUSH, original)
        except (OSError, termios.error):
            pass


def inspect_credential_store(connection):
    owner = call(
        connection,
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "GetNameOwner",
        GLib.Variant("(s)", (SERVICE_NAME,)),
        "(s)",
    ).unpack()[0]
    if not isinstance(owner, str) or not owner.startswith(":"):
        raise UnlockFailure(22)
    validate_private_contract(connection, owner)
    collection = call(
        connection,
        owner,
        SERVICE_PATH,
        "org.freedesktop.Secret.Service",
        "ReadAlias",
        GLib.Variant("(s)", ("default",)),
        "(o)",
    ).unpack()[0]
    if collection != LOGIN_COLLECTION:
        raise UnlockFailure(22)
    state = "locked" if collection_locked(connection, owner, collection) else "unlocked"
    return owner, state


def unlock_credential_store(connection, password_reader):
    owner, state = inspect_credential_store(connection)
    collection = LOGIN_COLLECTION
    if state == "unlocked":
        return "already-unlocked"
    password = password_reader()
    if not isinstance(password, bytearray) or not (1 <= len(password) <= 1024):
        raise UnlockFailure(21)
    session = None
    try:
        session = call(
            connection,
            owner,
            SERVICE_PATH,
            "org.freedesktop.Secret.Service",
            "OpenSession",
            GLib.Variant("(sv)", ("plain", GLib.Variant("s", ""))),
            "(vo)",
        ).unpack()[1]
        secret = GLib.Variant("(oayays)", (session, b"", password, "text/plain"))
        call(
            connection,
            owner,
            SERVICE_PATH,
            PRIVATE_INTERFACE,
            "UnlockWithMasterPassword",
            GLib.Variant("(o(oayays))", (collection, secret)),
            "()",
        )
        if collection_locked(connection, owner, collection):
            raise UnlockFailure(24)
        return "unlocked"
    finally:
        for index in range(len(password)):
            password[index] = 0
        if session is not None:
            try:
                call(
                    connection,
                    owner,
                    session,
                    "org.freedesktop.Secret.Session",
                    "Close",
                    GLib.Variant("()", ()),
                    "()",
                )
            except BaseException:
                pass


def open_connection():
    address = f"unix:path=/run/user/{os.getuid()}/bus"
    return Gio.DBusConnection.new_for_address_sync(
        address,
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
        | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        None,
        None,
    )


def main(connection_factory=None, password_reader=None, output=None, mode="unlock"):
    selected_mode = mode
    if selected_mode not in {"probe", "unlock"}:
        return 26
    selected_factory = open_connection if connection_factory is None else connection_factory
    selected_reader = read_password if password_reader is None else password_reader
    selected_output = sys.stdout if output is None else output
    connection = None
    try:
        connection = selected_factory()
        if selected_mode == "probe":
            owner, status = inspect_credential_store(connection)
        else:
            status = unlock_credential_store(connection, selected_reader)
    except UnlockFailure as error:
        return error.returncode
    except (KeyboardInterrupt, EOFError):
        return 25
    except BaseException:
        return 22 if selected_mode == "probe" else 26
    finally:
        if connection is not None:
            try:
                connection.close_sync(None)
            except BaseException:
                pass
    if selected_mode == "probe" and status in {"locked", "unlocked"}:
        selected_output.write(
            json.dumps(
                {"owner": owner, "status": status},
                separators=(",", ":"),
            )
            + "\\n"
        )
    elif selected_mode == "unlock" and status in {"already-unlocked", "unlocked"}:
        selected_output.write(
            json.dumps({"status": status}, separators=(",", ":")) + "\\n"
        )
    else:
        return 26
    selected_output.flush()
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == []:
        raise SystemExit(main(mode="unlock"))
    if sys.argv[1:] == ["probe"]:
        raise SystemExit(main(mode="probe"))
    raise SystemExit(26)
"""


def _kill_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass


def run_bounded(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    timeout_seconds: float,
    max_output_bytes: int,
    tty_input: bool = False,
) -> CommandResult:
    """Run a fixed child with bounded capture, deadline, and no interactive stdin."""

    selector: selectors.BaseSelector | None = None
    streams = {"stdout": bytearray(), "stderr": bytearray()}
    process: subprocess.Popen[bytes] | None = None
    tty_stream = None
    tty_state = None
    previous_signal_handlers: dict[int, object] = {}

    def cancel_on_signal(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    try:
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous_signal_handlers[signum] = signal.signal(signum, cancel_on_signal)
        try:
            if tty_input:
                tty_stream = open("/dev/tty", "r+b", buffering=0)
                if not os.isatty(tty_stream.fileno()):
                    raise OSError
                tty_state = termios.tcgetattr(tty_stream.fileno())
            process = subprocess.Popen(
                tuple(argv),
                env=dict(env),
                stdin=tty_stream if tty_stream is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                close_fds=True,
            )
        except (OSError, ValueError):
            raise CommandStartFailed from None
        selector = selectors.DefaultSelector()
        assert process.stdout is not None and process.stderr is not None
        for name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, name)
        deadline = time.monotonic() + timeout_seconds
        total = 0
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CommandTimeout
            events = selector.select(remaining)
            if not events:
                raise CommandTimeout
            for key, _mask in events:
                try:
                    chunk = os.read(key.fileobj.fileno(), 65536)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(key.fileobj)
                    key.fileobj.close()
                    continue
                total += len(chunk)
                if total > max_output_bytes:
                    raise CommandOutputTooLarge
                streams[key.data].extend(chunk)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CommandTimeout
        try:
            returncode = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise CommandTimeout from None
        return CommandResult(returncode, bytes(streams["stdout"]), bytes(streams["stderr"]))
    except BaseException:
        if process is not None:
            _kill_process_group(process)
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
        raise
    finally:
        for signum, previous_handler in previous_signal_handlers.items():
            signal.signal(signum, previous_handler)
        if selector is not None:
            selector.close()
        if process is not None:
            for stream in (process.stdout, process.stderr):
                if stream is not None and not stream.closed:
                    stream.close()
        if tty_stream is not None and tty_state is not None:
            try:
                termios.tcsetattr(tty_stream.fileno(), termios.TCSAFLUSH, tty_state)
            except (OSError, termios.error):
                pass
        if tty_stream is not None:
            tty_stream.close()


def run_streaming(argv: Sequence[str], *, env: Mapping[str, str]) -> int:
    """Run `board with` with inherited stdio and forwarded termination signals."""

    process: subprocess.Popen[bytes] | None = None
    previous_signal_handlers: dict[int, object] = {}

    def forward_signal(signum: int, _frame: object) -> None:
        if process is None:
            return
        try:
            os.killpg(process.pid, signum)
        except OSError:
            pass

    try:
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous_signal_handlers[signum] = signal.signal(signum, forward_signal)
        try:
            process = subprocess.Popen(
                tuple(argv),
                env=dict(env),
                start_new_session=True,
                close_fds=True,
            )
        except (OSError, ValueError):
            raise CommandStartFailed from None
        returncode = process.wait()
        return returncode if returncode >= 0 else 128 + abs(returncode)
    except BaseException:
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
            process.wait()
        raise
    finally:
        for signum, previous_handler in previous_signal_handlers.items():
            signal.signal(signum, previous_handler)


def _group_is_private_to_uid(gid: int, uid: int) -> bool:
    try:
        group = grp.getgrgid(gid)
        member_uids = {entry.pw_uid for entry in pwd.getpwall() if entry.pw_gid == gid}
        member_uids.update(pwd.getpwnam(name).pw_uid for name in group.gr_mem)
    except (KeyError, OSError):
        return False
    return member_uids <= {uid}


def _has_extended_posix_acl(path: Path, *, directory: bool) -> bool:
    names = ["system.posix_acl_access"]
    if directory:
        names.append("system.posix_acl_default")
    unsupported = {errno.ENODATA, errno.ENOTSUP, errno.EOPNOTSUPP}
    if hasattr(errno, "ENOATTR"):
        unsupported.add(errno.ENOATTR)
    for name in names:
        try:
            os.getxattr(path, name)
        except OSError as error:
            if error.errno in unsupported:
                continue
            return True
        else:
            return True
    return False


def _trusted_directory(path: Path, *, uid: int) -> bool:
    try:
        metadata = path.stat()
    except OSError:
        return False
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid not in {0, uid}:
        return False
    if metadata.st_mode & stat.S_IWOTH:
        return (
            metadata.st_uid == 0
            and bool(metadata.st_mode & stat.S_ISVTX)
            and not _has_extended_posix_acl(path, directory=True)
        )
    return (
        not (metadata.st_mode & stat.S_IWGRP)
        or _group_is_private_to_uid(metadata.st_gid, uid)
    ) and not _has_extended_posix_acl(path, directory=True)


def _validated_executable(path: Path, *, uid: int) -> str:
    try:
        resolved = path.resolve(strict=True)
        metadata = resolved.stat()
    except OSError:
        raise LauncherError("CONTROL_UNAVAILABLE") from None
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid not in {0, uid}
        or metadata.st_mode & stat.S_IWOTH
        or (metadata.st_mode & stat.S_IWGRP and not _group_is_private_to_uid(metadata.st_gid, uid))
        or _has_extended_posix_acl(resolved, directory=False)
        or not os.access(resolved, os.X_OK)
    ):
        raise LauncherError("CONTROL_UNAVAILABLE")
    original_parent = path.absolute().parent
    directory_chains = {original_parent, *original_parent.parents, resolved.parent, *resolved.parents}
    if any(not _trusted_directory(directory, uid=uid) for directory in directory_chains):
        raise LauncherError("CONTROL_UNAVAILABLE")
    return str(resolved)


def _validate_search_path(*, uid: int) -> None:
    """Validate every fixed PATH entry before any credential-bearing child starts."""

    for value in TRUSTED_PATH.split(":"):
        if not value or not value.startswith("/"):
            raise LauncherError("CONTROL_UNAVAILABLE")
        original = Path(value).absolute()
        try:
            resolved = original.resolve(strict=True)
            original_metadata = original.stat()
            resolved_metadata = resolved.stat()
        except OSError:
            raise LauncherError("CONTROL_UNAVAILABLE") from None
        if (
            not stat.S_ISDIR(original_metadata.st_mode)
            or not stat.S_ISDIR(resolved_metadata.st_mode)
            or original_metadata.st_mode & stat.S_IWOTH
            or resolved_metadata.st_mode & stat.S_IWOTH
        ):
            raise LauncherError("CONTROL_UNAVAILABLE")
        directory_chains = {original, *original.parents, resolved, *resolved.parents}
        if any(not _trusted_directory(directory, uid=uid) for directory in directory_chains):
            raise LauncherError("CONTROL_UNAVAILABLE")


def _trusted_tool(name: str, *, uid: int) -> str:
    _validate_search_path(uid=uid)
    for directory in TRUSTED_PATH.split(":"):
        candidate = Path(directory) / name
        if candidate.exists():
            return _validated_executable(candidate, uid=uid)
    raise LauncherError("CONTROL_UNAVAILABLE")


def resolve_host_tools(home: Path, *, uid: int) -> HostTools:
    """Resolve fixed production tools without consulting ambient PATH."""

    node_candidates = (home / ".local/bin/node", Path("/usr/local/bin/node"), Path("/usr/bin/node"))
    node: str | None = None
    for candidate in node_candidates:
        if candidate.exists():
            node = _validated_executable(candidate, uid=uid)
            break
    if node is None:
        raise LauncherError("CONTROL_UNAVAILABLE")
    return HostTools(
        python=_validated_executable(Path("/usr/bin/python3"), uid=uid),
        gh=_trusted_tool("gh", uid=uid),
        node=node,
        control=_validated_executable(home / ".local/bin/jhw-control", uid=uid),
    )


def _base_identity_environment(home: Path, source: Mapping[str, str], *, uid: int) -> dict[str, str]:
    try:
        username = pwd.getpwuid(uid).pw_name
    except KeyError:
        username = str(uid)
    locale = source.get("LANG", "C.UTF-8")
    if re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", locale) is None:
        locale = "C.UTF-8"
    return {
        "HOME": str(home),
        "LANG": locale,
        "LOGNAME": username,
        "NO_COLOR": "1",
        "PATH": TRUSTED_PATH,
        "USER": username,
    }


def _validated_session_bus(runtime: Path, *, uid: int) -> Path:
    bus = runtime / "bus"
    try:
        runtime_metadata = runtime.lstat()
        bus_metadata = bus.lstat()
    except OSError:
        raise LauncherError("OS_CREDENTIAL_STORE_UNAVAILABLE") from None
    if (
        not stat.S_ISDIR(runtime_metadata.st_mode)
        or runtime_metadata.st_uid != uid
        or stat.S_IMODE(runtime_metadata.st_mode) & 0o077
        or _has_extended_posix_acl(runtime, directory=True)
        or not stat.S_ISSOCK(bus_metadata.st_mode)
        or bus_metadata.st_uid != uid
        or _has_extended_posix_acl(bus, directory=False)
        or any(not _trusted_directory(parent, uid=uid) for parent in runtime.parents)
    ):
        raise LauncherError("OS_CREDENTIAL_STORE_UNAVAILABLE")
    return bus


def _session_bus_environment(*, uid: int) -> dict[str, str]:
    runtime = Path(f"/run/user/{uid}")
    bus = _validated_session_bus(runtime, uid=uid)
    return {
        "XDG_RUNTIME_DIR": str(runtime),
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={bus}",
    }


def _provider_environment(home: Path, source: Mapping[str, str], *, uid: int) -> dict[str, str]:
    env = _base_identity_environment(home, source, uid=uid)
    env.update(_session_bus_environment(uid=uid))
    env["GH_PROMPT_DISABLED"] = "1"
    return env


def _keyring_environment(home: Path, source: Mapping[str, str], *, uid: int) -> dict[str, str]:
    env = _provider_environment(home, source, uid=uid)
    env["PYTHON_KEYRING_BACKEND"] = SAFE_KEYRING_BACKEND
    return env


def _runtime_session_binding_environment(source: Mapping[str, str]) -> dict[str, str]:
    """Forward only the validated immutable-runtime session pin."""

    binding = source.get("JHW_RUNTIME_SESSION_BINDING")
    if binding is None:
        return {}
    if RUNTIME_SESSION_BINDING_RE.fullmatch(binding) is None:
        raise LauncherError("RUNTIME_SESSION_BINDING_INVALID")
    return {"JHW_RUNTIME_SESSION_BINDING": binding}


def _child_environment(
    home: Path,
    source: Mapping[str, str],
    config: Mapping[str, str],
    credentials: Credentials,
    *,
    uid: int,
) -> dict[str, str]:
    env = _base_identity_environment(home, source, uid=uid)
    env.update(
        {
            "GCM_INTERACTIVE": "Never",
            "GIT_TERMINAL_PROMPT": "0",
            **config,
            "GH_PROJECT_TOKEN": credentials.project,
            "GH_REPO_TOKEN": credentials.repository,
            "NOTION_API_KEY": credentials.notion,
        }
    )
    env.update(_runtime_session_binding_environment(source))
    socket_path = source.get("SSH_AUTH_SOCK")
    if socket_path:
        try:
            metadata = os.stat(socket_path, follow_symlinks=False)
        except OSError:
            metadata = None
        if metadata is not None and stat.S_ISSOCK(metadata.st_mode) and metadata.st_uid == uid:
            env["SSH_AUTH_SOCK"] = socket_path
    return env


def _board_environment(
    home: Path,
    source: Mapping[str, str],
    config: Mapping[str, str],
    *,
    uid: int,
) -> dict[str, str]:
    """Build a config-only environment for local board operations.

    `board with` deliberately runs an operator-selected child, so no Project,
    Repository, or Notion credential may enter the control process that will
    become that child's parent.
    """

    env = _base_identity_environment(home, source, uid=uid)
    env.update({"GCM_INTERACTIVE": "Never", "GIT_TERMINAL_PROMPT": "0", **config})
    env.update(_runtime_session_binding_environment(source))
    socket_path = source.get("SSH_AUTH_SOCK")
    if socket_path:
        try:
            metadata = os.stat(socket_path, follow_symlinks=False)
        except OSError:
            metadata = None
        if metadata is not None and stat.S_ISSOCK(metadata.st_mode) and metadata.st_uid == uid:
            env["SSH_AUTH_SOCK"] = socket_path
    return env


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise LauncherError("CREDENTIAL_PROVIDER_INVALID")
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> None:
    raise ValueError("non-standard JSON numeric constant")


def _finite_json_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("non-finite JSON float")
    return parsed


def _parse_json(payload: bytes) -> object:
    try:
        return json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
            parse_float=_finite_json_float,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise LauncherError("CREDENTIAL_PROVIDER_INVALID") from None


def _unlock_credential_store(
    runner: Callable[..., CommandResult],
    python: str,
    env: Mapping[str, str],
) -> ProgramResult:
    try:
        result = runner(
            (python, "-I", "-c", UNLOCK_HELPER),
            env=env,
            timeout_seconds=UNLOCK_TIMEOUT_SECONDS,
            max_output_bytes=1024,
            tty_input=True,
        )
    except CommandTimeout:
        raise LauncherError("OS_CREDENTIAL_STORE_UNLOCK_TIMEOUT") from None
    except CommandOutputTooLarge:
        raise LauncherError("OS_CREDENTIAL_STORE_UNLOCK_FAILED") from None
    except KeyboardInterrupt:
        raise LauncherError("COMMAND_ABORTED") from None
    except (CommandStartFailed, OSError, ValueError):
        raise LauncherError(
            "INTERACTIVE_TTY_REQUIRED",
            action="run jhw-control-host unlock from an interactive terminal",
        ) from None
    if result.returncode != 0:
        if result.returncode == 20:
            raise LauncherError(
                "KEYRING_RUNTIME_UNAVAILABLE",
                action="install keyring and SecretStorage for /usr/bin/python3",
            )
        if result.returncode == 21:
            raise LauncherError(
                "INTERACTIVE_TTY_REQUIRED",
                action="run jhw-control-host unlock from an interactive terminal",
            )
        if result.returncode == 22:
            raise LauncherError("OS_CREDENTIAL_STORE_UNAVAILABLE")
        if result.returncode == 23:
            raise LauncherError("OS_CREDENTIAL_STORE_UNLOCK_UNSUPPORTED")
        if result.returncode == 25:
            raise LauncherError("COMMAND_ABORTED")
        raise LauncherError("OS_CREDENTIAL_STORE_UNLOCK_FAILED")
    if result.stderr:
        raise LauncherError("OS_CREDENTIAL_STORE_UNLOCK_FAILED")
    try:
        payload = _parse_json(result.stdout)
    except LauncherError:
        raise LauncherError("OS_CREDENTIAL_STORE_UNLOCK_FAILED") from None
    if (
        not isinstance(payload, dict)
        or set(payload) != {"status"}
        or payload.get("status") not in {"unlocked", "already-unlocked"}
    ):
        raise LauncherError("OS_CREDENTIAL_STORE_UNLOCK_FAILED")
    return ProgramResult(
        0,
        stdout=_json_bytes({"command": "unlock", "result": {"status": payload["status"]}}),
    )


def _probe_credential_store(
    runner: Callable[..., CommandResult],
    python: str,
    env: Mapping[str, str],
) -> str:
    unavailable = LauncherError("OS_CREDENTIAL_STORE_UNAVAILABLE")
    try:
        result = runner(
            (python, "-I", "-c", UNLOCK_HELPER, "probe"),
            env=env,
            timeout_seconds=PROVIDER_TIMEOUT_SECONDS,
            max_output_bytes=1024,
            tty_input=False,
        )
    except KeyboardInterrupt:
        raise
    except (CommandTimeout, CommandOutputTooLarge, CommandStartFailed, OSError, ValueError):
        raise unavailable from None
    if result.returncode != 0:
        if result.returncode == 20:
            raise LauncherError(
                "KEYRING_RUNTIME_UNAVAILABLE",
                action="install keyring and SecretStorage for /usr/bin/python3",
            )
        if result.returncode == 23:
            raise LauncherError("OS_CREDENTIAL_STORE_UNLOCK_UNSUPPORTED")
        raise unavailable
    if result.stderr:
        raise unavailable
    try:
        payload = _parse_json(result.stdout)
    except LauncherError:
        raise unavailable from None
    if not isinstance(payload, dict) or set(payload) != {"owner", "status"}:
        raise unavailable
    owner = payload.get("owner")
    status = payload.get("status")
    if not isinstance(owner, str) or DBUS_UNIQUE_NAME_RE.fullmatch(owner) is None:
        raise unavailable
    if status == "locked":
        raise LauncherError(
            "OS_CREDENTIAL_STORE_LOCKED",
            action="jhw-control-host unlock",
        )
    if status != "unlocked":
        raise unavailable
    return owner


def _secret(value: object, code: str) -> str:
    if not isinstance(value, str):
        raise LauncherError(code)
    encoded = value.encode("utf-8")
    if not (8 <= len(encoded) <= MAX_SECRET_BYTES):
        raise LauncherError(code)
    if value != value.strip() or any(not 0x21 <= ord(character) <= 0x7E for character in value):
        raise LauncherError(code)
    return value


def _provider_call(
    runner: Callable[..., CommandResult],
    argv: Sequence[str],
    env: Mapping[str, str],
) -> CommandResult:
    try:
        return runner(
            tuple(argv),
            env=env,
            timeout_seconds=PROVIDER_TIMEOUT_SECONDS,
            max_output_bytes=MAX_PROVIDER_OUTPUT_BYTES,
        )
    except CommandTimeout:
        raise LauncherError("CREDENTIAL_PROVIDER_TIMEOUT") from None
    except CommandOutputTooLarge:
        raise LauncherError("CREDENTIAL_PROVIDER_OUTPUT_TOO_LARGE") from None
    except (CommandStartFailed, OSError, ValueError):
        raise LauncherError("CREDENTIAL_PROVIDER_UNAVAILABLE") from None


def _load_keyring_credentials(
    runner: Callable[..., CommandResult],
    tools: HostTools,
    env: Mapping[str, str],
) -> tuple[str, str]:
    result = _provider_call(runner, (tools.python, "-I", "-c", KEYRING_HELPER), env)
    if result.returncode != 0:
        if result.returncode == 20:
            raise LauncherError(
                "KEYRING_RUNTIME_UNAVAILABLE",
                action="install keyring and SecretStorage for /usr/bin/python3",
            )
        if result.returncode == 21:
            raise LauncherError(
                "OS_CREDENTIAL_STORE_LOCKED",
                action="jhw-control-host unlock",
            )
        raise LauncherError(
            "OS_CREDENTIAL_STORE_UNAVAILABLE",
            action="ensure the OS Secret Service session is running",
        )
    payload = _parse_json(result.stdout)
    if not isinstance(payload, dict) or payload.get("backend") != SAFE_KEYRING_BACKEND:
        raise LauncherError("OS_CREDENTIAL_STORE_UNAVAILABLE")
    try:
        project = _secret(payload.get("project"), "PROJECT_CREDENTIAL_UNAVAILABLE")
    except LauncherError:
        raise LauncherError(
            "PROJECT_CREDENTIAL_UNAVAILABLE",
            action="/usr/bin/python3 -I -m keyring --keyring-backend keyring.backends.SecretService.Keyring set jhw-control GH_PROJECT_TOKEN",
        ) from None
    try:
        notion = _secret(payload.get("notion"), "NOTION_CREDENTIAL_UNAVAILABLE")
    except LauncherError:
        raise LauncherError(
            "NOTION_CREDENTIAL_UNAVAILABLE",
            action="/usr/bin/python3 -I -m keyring --keyring-backend keyring.backends.SecretService.Keyring set jhw-control NOTION_API_KEY",
        ) from None
    return project, notion


def _load_repository_credential(
    runner: Callable[..., CommandResult],
    tools: HostTools,
    env: Mapping[str, str],
    *,
    owner: str,
) -> str:
    login_action = "gh auth login --hostname github.com --git-protocol ssh --web"
    unavailable = LauncherError(
        "REPOSITORY_CREDENTIAL_UNAVAILABLE",
        action=login_action,
    )
    result = _provider_call(
        runner,
        (
            tools.gh,
            "auth",
            "status",
            "--hostname",
            "github.com",
            "--active",
            "--show-token",
            "--json",
            "hosts",
        ),
        env,
    )
    if result.returncode != 0:
        raise unavailable
    try:
        payload = _parse_json(result.stdout)
    except LauncherError:
        raise LauncherError(
            "REPOSITORY_CREDENTIAL_UNAVAILABLE",
            action=login_action,
        ) from None
    if not isinstance(payload, dict) or set(payload) != {"hosts"}:
        raise LauncherError(
            "REPOSITORY_CREDENTIAL_UNAVAILABLE",
            action=login_action,
        )
    hosts = payload.get("hosts")
    if not isinstance(hosts, dict) or set(hosts) != {"github.com"}:
        raise unavailable
    entries = hosts.get("github.com")
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
        raise unavailable
    entry = entries[0]
    if entry.get("tokenSource") != "keyring":
        raise LauncherError(
            "REPOSITORY_CREDENTIAL_NOT_SECURE",
            action=login_action,
        )
    if (
        entry.get("active") is not True
        or entry.get("host") != "github.com"
        or entry.get("login") != owner
        or entry.get("state") != "success"
    ):
        raise unavailable
    try:
        return _secret(entry.get("token"), "REPOSITORY_CREDENTIAL_UNAVAILABLE")
    except LauncherError:
        raise unavailable from None


def _allowed_invocation(argv: Sequence[str]) -> bool:
    values = tuple(argv)
    return (
        values == ("unlock",)
        or values == ("preflight",)
        or _repository_register_invocation(values)
        or _project_register_invocation(values)
        or values[:2] == ("portfolio", "status")
        or (len(values) >= 2 and values[0] == "board" and values[1] in BOARD_SUBCOMMANDS)
        or (
            len(values) >= 2
            and values[0] == "task"
            and values[1] in TASK_SUBCOMMAND_SET
        )
    )


def _repository_register_invocation(argv: Sequence[str]) -> bool:
    values = tuple(argv)
    if len(values) not in {8, 10} or values[:2] != ("repository", "register"):
        return False
    if values[2] != "--repo-id" or REPO_ID_RE.fullmatch(values[3]) is None:
        return False
    if values[4] != "--slug" or GITHUB_SLUG_RE.fullmatch(values[5]) is None:
        return False
    if values[6] != "--repo-path":
        return False
    repository_path = values[7]
    try:
        repository_path_bytes = repository_path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    if (
        not repository_path.startswith("/")
        or "\x00" in repository_path
        or len(repository_path_bytes) > 4096
    ):
        return False
    return len(values) == 8 or values[8:] == ("--allow-public", "true")


def _project_register_invocation(argv: Sequence[str]) -> bool:
    if tuple(argv[:2]) != ("project", "register"):
        return False
    scalar_flags = {
        "--project", "--title", "--objective", "--status", "--priority",
        "--health", "--next-action", "--last-reviewed",
    }
    if len(argv) % 2 or len(argv) > 2 + 2 * (len(scalar_flags) + 64):
        return False
    fields: dict[str, str] = {}
    repositories: set[str] = set()
    for flag, value in zip(argv[2::2], argv[3::2]):
        if value.startswith("--") or "\x00" in value:
            return False
        if flag == "--repo-id":
            if REPO_ID_RE.fullmatch(value) is None or value in repositories:
                return False
            repositories.add(value)
        elif flag in scalar_flags and flag not in fields:
            fields[flag] = value
        else:
            return False
    if fields.keys() != scalar_flags or not repositories:
        return False
    if (
        PROJECT_ID_RE.fullmatch(fields["--project"]) is None
        or fields["--status"] not in {"proposed", "active", "paused", "completed", "cancelled"}
        or fields["--priority"] not in {"P0", "P1", "P2", "P3"}
        or fields["--health"] not in {"on-track", "at-risk", "blocked", "unknown"}
    ):
        return False

    # Match the consumer's JS trim() and UTF-16 limits without rewriting argv.
    action = fields["--next-action"]
    try:
        _bounded_zod_text(fields["--title"].strip(JS_WHITESPACE), maximum=256)
        _bounded_zod_text(fields["--objective"].strip(JS_WHITESPACE), maximum=4096)
        _bounded_zod_text(action, maximum=165)
    except LauncherError:
        return False
    # portfolio status prints this text twice, as JSON and as Markdown cells, on one page capped at
    # MAX_CONTROL_OUTPUT_BYTES beside the repository list. A Project that cannot fit breaks every page.
    text = [fields["--title"], fields["--objective"], action, *repositories]
    printed = json.dumps([*text, *(value.replace("|", "\\|") for value in text)], ensure_ascii=False)
    if len(printed.encode("utf-8")) > MAX_PROJECT_REGISTER_PAGE_BYTES:
        return False
    waiting = re.fullmatch(r"wait:[^\x00-\x1f\x7f]{1,160}", action) is not None
    if not waiting and not (action.startswith("task:") and TASK_ID_RE.fullmatch(action[5:])):
        return False
    if fields["--status"] == "active" and waiting != (fields["--health"] == "blocked"):
        return False
    reviewed = fields["--last-reviewed"]
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", reviewed) is None:
        return False
    try:
        datetime.strptime(reviewed, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _board_invocation(argv: Sequence[str]) -> bool:
    values = tuple(argv)
    return len(values) >= 2 and values[0] == "board" and values[1] in BOARD_SUBCOMMANDS


def _task_requires_preflight(argv: Sequence[str]) -> bool:
    values = tuple(argv)
    if len(values) < 2 or values[0] != "task":
        return False
    if values[1] in MUTATING_TASK_SUBCOMMANDS:
        return True
    if values[1] != "recover":
        return False
    action_positions = [
        index for index, value in enumerate(values)
        if value == "--action"
    ]
    return not (
        len(action_positions) == 1
        and action_positions[0] + 1 < len(values)
        and values[action_positions[0] + 1] == "status"
    )


def _requires_preflight(argv: Sequence[str]) -> bool:
    values = tuple(argv)
    return (
        values[:2] == ("project", "register")
        or _repository_register_invocation(values)
        or _task_requires_preflight(values)
    )


def _control_call(
    runner: Callable[..., CommandResult],
    tools: HostTools,
    argv: Sequence[str],
    env: Mapping[str, str],
) -> CommandResult:
    try:
        return runner(
            (tools.node, tools.control, *argv),
            env=env,
            timeout_seconds=CONTROL_TIMEOUT_SECONDS,
            max_output_bytes=MAX_CONTROL_OUTPUT_BYTES,
        )
    except CommandTimeout:
        raise LauncherError("CONTROL_TIMEOUT") from None
    except CommandOutputTooLarge:
        raise LauncherError("CONTROL_OUTPUT_TOO_LARGE") from None
    except (CommandStartFailed, OSError, ValueError):
        raise LauncherError("CONTROL_UNAVAILABLE") from None


def _exact_object(value: object, required: set[str], optional: set[str] | None = None) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    allowed = required | (set() if optional is None else optional)
    if set(value) - allowed or not required.issubset(value):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return value


def _required_object(value: object, required: set[str]) -> dict[str, object]:
    if (
        not isinstance(value, dict)
        or not all(isinstance(key, str) for key in value)
        or not required.issubset(value)
    ):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return value


def _bounded_text(value: object, *, maximum: int = 4096) -> str:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > maximum:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return value


def _bounded_zod_text(value: object, *, maximum: int) -> str:
    if not isinstance(value, str) or not value:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    if any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    utf16_units = len(value.encode("utf-16-le")) // 2
    if utf16_units > maximum:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return value


def _bounded_zod_utf8_text(value: object, *, maximum: int) -> str:
    text = _bounded_zod_text(value, maximum=maximum)
    if len(text.encode("utf-8")) > maximum:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return text


def _canonical_id(value: object, pattern: re.Pattern[str]) -> str:
    text = _bounded_text(value, maximum=128)
    if pattern.fullmatch(text) is None:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return text


def _requested_id(
    command: Sequence[str],
    flag: str,
    pattern: re.Pattern[str],
) -> str | None:
    positions = [index for index, value in enumerate(command) if value == flag]
    if not positions:
        return None
    if len(positions) != 1 or positions[0] + 1 >= len(command):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return _canonical_id(command[positions[0] + 1], pattern)


def _requested_literal(request: Sequence[str], flag: str, allowed: set[str]) -> str:
    positions = [index for index, value in enumerate(request) if value == flag]
    if len(positions) != 1 or positions[0] + 1 >= len(request):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    selected = _bounded_text(request[positions[0] + 1], maximum=32)
    if selected not in allowed:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return selected


def _timestamp(value: object) -> str:
    text = _bounded_text(value, maximum=64)
    if OFFSET_DATETIME_RE.fullmatch(text) is None:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise LauncherError("CONTROL_OUTPUT_INVALID") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return text


def _worktree_coordinates(task_id: str, worktree_value: object, branch_value: object) -> tuple[str, str]:
    worktree_ref = _canonical_id(worktree_value, WORKTREE_REF_RE)
    branch = _bounded_text(branch_value, maximum=255)
    if (
        not worktree_ref.startswith(f"wt-{task_id[-12:]}-")
        or branch != f"task/{worktree_ref[3:]}"
    ):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return worktree_ref, branch


def _warning(value: object, *, registration: bool) -> dict[str, str]:
    warning = _exact_object(value, {"code"})
    code = warning.get("code")
    allowed = (
        {"REGISTRATION_RECORD_UNREADABLE", "REGISTRATION_RECORD_UNWRITABLE", "REGISTRATION_RECORD_AT_CAPACITY"}
        if registration
        else {"JOURNAL_WRITE_FAILED"}
    )
    if code not in allowed:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return {"code": str(code)}


def _output_warnings(payload: Mapping[str, object]) -> dict[str, object]:
    warnings: dict[str, object] = {}
    if "journal_warning" in payload:
        warnings["journal_warning"] = _warning(payload["journal_warning"], registration=False)
    if "registration_record_warning" in payload:
        warnings["registration_record_warning"] = _warning(
            payload["registration_record_warning"],
            registration=True,
        )
    return warnings


def _control_json(payload: bytes) -> dict[str, object]:
    try:
        parsed = _parse_json(payload)
    except LauncherError:
        raise LauncherError("CONTROL_OUTPUT_INVALID") from None
    if not isinstance(parsed, dict):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return parsed


def _validate_preflight_result(value: object) -> dict[str, object]:
    result = _exact_object(value, {"status", "checks"})
    if result.get("status") != "ready":
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    checks = _exact_object(
        result.get("checks"),
        {
            "credentials", "authority", "notion_guard", "project",
            "registry_repository", "registry_issue", "registry_git",
        },
    )
    if any(checks[name] != "ok" for name in checks):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return {"status": "ready", "checks": {name: "ok" for name in sorted(checks)}}


def _validate_portfolio_result(value: object) -> dict[str, object]:
    result = _exact_object(
        value,
        {"page_id", "markdown", "items", "repositories", "truncated", "total_items"},
        {"next_page_id"},
    )
    page_id = _bounded_text(result.get("page_id"), maximum=32)
    if re.fullmatch(r"page-[1-9][0-9]*", page_id) is None:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    if not isinstance(result.get("markdown"), str) or len(result["markdown"].encode("utf-8")) > 12 * 1024:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    truncated = result.get("truncated")
    total_items = result.get("total_items")
    if not isinstance(truncated, bool) or not isinstance(total_items, int) or isinstance(total_items, bool) or total_items < 0:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    next_page = result.get("next_page_id")
    if (next_page is not None) != truncated:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    if next_page is not None and re.fullmatch(r"page-[1-9][0-9]*", _bounded_text(next_page, maximum=32)) is None:
        raise LauncherError("CONTROL_OUTPUT_INVALID")

    raw_items = result.get("items")
    if not isinstance(raw_items, list) or len(raw_items) > 20:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    items: list[dict[str, object]] = []
    for raw in raw_items:
        item = _exact_object(
            raw,
            {"project_item_id", "source_node_id", "project_id", "title", "objective", "repo_ids", "fields", "stale"},
        )
        _bounded_zod_utf8_text(item.get("project_item_id"), maximum=256)
        _bounded_zod_utf8_text(item.get("source_node_id"), maximum=128)
        project_id = _canonical_id(item.get("project_id"), PROJECT_ID_RE)
        title = _bounded_zod_text(item.get("title"), maximum=256)
        _bounded_zod_text(item.get("objective"), maximum=4096)
        repo_ids = item.get("repo_ids")
        if not isinstance(repo_ids, list) or not (1 <= len(repo_ids) <= 64):
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        selected_repo_ids = [_canonical_id(repo_id, REPO_ID_RE) for repo_id in repo_ids]
        fields = _exact_object(item.get("fields"), {"status", "priority", "health", "next_action", "last_reviewed"})
        if (
            fields.get("status") not in {"proposed", "active", "paused", "completed", "cancelled"}
            or fields.get("priority") not in {"P0", "P1", "P2", "P3"}
            or fields.get("health") not in {"on-track", "at-risk", "blocked", "unknown"}
        ):
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        next_action = _bounded_zod_text(fields.get("next_action"), maximum=165)
        if (
            re.fullmatch(rf"task:{TASK_ID_RE.pattern[1:-1]}", next_action) is None
            and re.fullmatch(r"wait:[^\x00-\x1f\x7f]{1,160}", next_action) is None
        ):
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        last_reviewed = _bounded_text(fields.get("last_reviewed"), maximum=10)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", last_reviewed) is None:
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        try:
            datetime.strptime(last_reviewed, "%Y-%m-%d")
        except ValueError:
            raise LauncherError("CONTROL_OUTPUT_INVALID") from None
        if not isinstance(item.get("stale"), bool):
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        items.append({"project_id": project_id, "title": title, "repo_ids": selected_repo_ids})

    raw_repositories = result.get("repositories")
    if not isinstance(raw_repositories, list):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    repositories: list[dict[str, object]] = []
    for raw in raw_repositories:
        repository = _exact_object(raw, {"repo_id", "slug", "allow_public"})
        repo_id = _canonical_id(repository.get("repo_id"), REPO_ID_RE)
        slug = _bounded_text(repository.get("slug"), maximum=140)
        if GITHUB_SLUG_RE.fullmatch(slug) is None or not isinstance(repository.get("allow_public"), bool):
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        repositories.append({"repo_id": repo_id, "slug": slug, "allow_public": repository["allow_public"]})
    return {
        "page_id": page_id,
        "items": items,
        "repositories": repositories,
        "truncated": truncated,
        "total_items": total_items,
        **({"next_page_id": next_page} if next_page is not None else {}),
    }


def _validate_repository_register_result(
    value: object,
    *,
    request: Sequence[str],
) -> dict[str, object]:
    result = _exact_object(value, {"repo_id", "slug", "allow_public", "created"})
    repo_id = _canonical_id(result.get("repo_id"), REPO_ID_RE)
    slug = _bounded_text(result.get("slug"), maximum=140)
    allow_public = result.get("allow_public")
    created = result.get("created")
    if (
        GITHUB_SLUG_RE.fullmatch(slug) is None
        or not isinstance(allow_public, bool)
        or not isinstance(created, bool)
        or repo_id != request[3]
        or slug.casefold() != request[5].casefold()
        or allow_public != (len(request) == 10)
    ):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return {
        "repo_id": repo_id,
        "slug": slug,
        "allow_public": allow_public,
        "created": created,
    }


def _validate_project_register_result(value: object, *, request: Sequence[str]) -> dict[str, object]:
    result = _exact_object(value, {"project_id", "project_item_id", "source_node_id"})
    requested_project = _requested_id(request, "--project", PROJECT_ID_RE)
    if requested_project is None or result["project_id"] != requested_project:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    for field, maximum in (("project_item_id", 256), ("source_node_id", 128)):
        node_id = _bounded_zod_utf8_text(result[field], maximum=maximum)
        if os.path.isabs(node_id) or any(ord(char) < 0x20 or ord(char) == 0x7F for char in node_id):
            raise LauncherError("CONTROL_OUTPUT_INVALID")
    return result


def _validate_latest_handoff(value: object, *, task_id: str) -> dict[str, object]:
    handoff = _exact_object(value, {"handoff_pointer", "claim_id", "generated_at", "sections", "truncated"})
    claim_id = _canonical_id(handoff.get("claim_id"), CLAIM_ID_RE)
    pointer = _bounded_text(handoff.get("handoff_pointer"), maximum=512)
    if pointer != f"handoffs/{task_id}/{claim_id}.md":
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    sections = _exact_object(handoff.get("sections"), set(HANDOFF_SECTION_NAMES))
    if any(not isinstance(text, str) for text in sections.values()) or not isinstance(handoff.get("truncated"), bool):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return {
        "handoff_pointer": pointer,
        "claim_id": claim_id,
        "generated_at": _timestamp(handoff.get("generated_at")),
        "sections": sections,
        "truncated": handoff["truncated"],
    }


def _validate_task_start_result(
    value: object,
    *,
    build_host: str,
    request: Sequence[str],
) -> dict[str, object]:
    result = _required_object(
        value,
        {"task", "claim", "branch", "worktree_ref"},
    )
    task = _required_object(
        result.get("task"),
        {"task_id", "project_id", "repo_id"},
    )
    claim = _required_object(
        result.get("claim"),
        {"task_id", "claim_id", "project_id", "repo_id", "host", "branch", "worktree_ref", "started_at"},
    )
    task_id = _canonical_id(task.get("task_id"), TASK_ID_RE)
    claim_id = _canonical_id(claim.get("claim_id"), CLAIM_ID_RE)
    project_id = _canonical_id(task.get("project_id"), PROJECT_ID_RE)
    repo_id = _canonical_id(task.get("repo_id"), REPO_ID_RE)
    requested_task_id = _requested_id(request, "--task", TASK_ID_RE)
    requested_project_id = _requested_id(request, "--project", PROJECT_ID_RE)
    requested_repo_id = _requested_id(request, "--repo-id", REPO_ID_RE)
    worktree_ref, branch = _worktree_coordinates(
        task_id,
        result.get("worktree_ref"),
        result.get("branch"),
    )
    if (
        claim.get("task_id") != task_id
        or claim.get("project_id") != project_id
        or claim.get("repo_id") != repo_id
        or claim.get("branch") != branch
        or claim.get("worktree_ref") != worktree_ref
        or claim.get("host") != build_host
        or (requested_task_id is not None and task_id != requested_task_id)
        or (requested_project_id is not None and project_id != requested_project_id)
        or (requested_repo_id is not None and repo_id != requested_repo_id)
    ):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    _timestamp(claim.get("started_at"))
    projected: dict[str, object] = {
        "task_id": task_id,
        "claim_id": claim_id,
        "branch": branch,
        "worktree_ref": worktree_ref,
    }
    if "latest_handoff" in result:
        projected["latest_handoff"] = _validate_latest_handoff(result["latest_handoff"], task_id=task_id)
    return projected


def _validate_task_finish_result(value: object, *, request: Sequence[str]) -> dict[str, object]:
    result = _required_object(
        value,
        {"task_id", "claim_id", "status", "released_at", "worktree_removed"},
    )
    task_id = _canonical_id(result["task_id"], TASK_ID_RE)
    claim_id = _canonical_id(result["claim_id"], CLAIM_ID_RE)
    requested_task = _requested_id(request, "--task", TASK_ID_RE)
    requested_claim = _requested_id(request, "--claim", CLAIM_ID_RE)
    requested_status = _requested_literal(request, "--status", {"completed", "handoff", "abandoned"})
    if (task_id, claim_id, result["status"]) != (requested_task, requested_claim, requested_status):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    released_at = _timestamp(result["released_at"])
    removed = result["worktree_removed"]
    if not isinstance(removed, bool):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    cleanup = result.get("cleanup_error")
    pointer = result.get("handoff_pointer")
    projected: dict[str, object] = {
        "task_id": task_id,
        "claim_id": claim_id,
        "status": requested_status,
        "released_at": released_at,
        "worktree_removed": removed,
    }
    if requested_status == "handoff":
        expected_pointer = f"handoffs/{task_id}/{claim_id}.md"
        if removed or cleanup is not None or pointer != expected_pointer:
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        projected["handoff_pointer"] = expected_pointer
    else:
        if pointer is not None:
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        if cleanup is None:
            if not removed:
                raise LauncherError("CONTROL_OUTPUT_INVALID")
        else:
            if cleanup != "WORKTREE_CLEANUP_FAILED" or removed:
                raise LauncherError("CONTROL_OUTPUT_INVALID")
            projected["cleanup_error"] = cleanup
    return projected


def _validate_generic_task_result(value: object) -> dict[str, object]:
    return dict(_required_object(value, set()))


def _validate_retained_claim(value: object, *, request: Sequence[str]) -> dict[str, object]:
    retained = _required_object(value, {"task_id", "claim_id", "state"})
    task_id = _canonical_id(retained["task_id"], TASK_ID_RE)
    requested_task = _requested_id(request, "--task", TASK_ID_RE)
    state = retained["state"]
    if (
        requested_task is not None and task_id != requested_task
    ) or not isinstance(state, str) or state not in {"active", "released"}:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return {
        "task_id": task_id,
        "claim_id": _canonical_id(retained["claim_id"], CLAIM_ID_RE),
        "state": state,
    }


def _validate_retained_task(value: object, *, request: Sequence[str]) -> dict[str, object]:
    retained = _required_object(value, {"task_id"})
    task_id = _canonical_id(retained["task_id"], TASK_ID_RE)
    requested_task = _requested_id(request, "--task", TASK_ID_RE)
    if requested_task is not None and task_id != requested_task:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return {"task_id": task_id}


def _validate_conflicting_claim(
    value: object,
    *,
    request: Sequence[str],
) -> dict[str, object]:
    conflict = _required_object(
        value,
        {"task_id", "claim_id", "host", "branch", "worktree_ref", "started_at"},
    )
    task_id = _canonical_id(conflict["task_id"], TASK_ID_RE)
    requested_task = _requested_id(request, "--task", TASK_ID_RE)
    if requested_task is not None and task_id != requested_task:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    worktree_ref, branch = _worktree_coordinates(
        task_id,
        conflict["worktree_ref"],
        conflict["branch"],
    )
    return {
        "task_id": task_id,
        "claim_id": _canonical_id(conflict["claim_id"], CLAIM_ID_RE),
        "host": _bounded_text(conflict["host"], maximum=255),
        "branch": branch,
        "worktree_ref": worktree_ref,
        "started_at": _timestamp(conflict["started_at"]),
    }


def _board_id(value: object) -> str:
    return _canonical_id(value, BOARD_ID_RE)


def _holder_id(value: object) -> str:
    return _canonical_id(value, HOLDER_ID_RE)


def _reservation_id(value: object) -> str:
    return _canonical_id(value, RESERVATION_ID_RE)


def _nonnegative_integer(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return value


def _validate_board_interfaces(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list) or len(value) > 8:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    interfaces: list[dict[str, str]] = []
    for raw in value:
        interface = _exact_object(raw, {"type", "address"})
        kind = interface["type"]
        if kind not in {"ethernet", "wireless", "serial"}:
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        interfaces.append({
            "type": str(kind),
            "address": _bounded_text(interface["address"], maximum=255),
        })
    return interfaces


def _validate_board_summary(value: object) -> dict[str, object]:
    summary = _exact_object(
        value,
        {"board_id", "interfaces", "holder_count", "reservation_count", "expired_holder_count"},
        {"description", "recovery_guard_armed"},
    )
    projected: dict[str, object] = {
        "board_id": _board_id(summary["board_id"]),
        "interfaces": _validate_board_interfaces(summary["interfaces"]),
        "holder_count": _nonnegative_integer(summary["holder_count"]),
        "reservation_count": _nonnegative_integer(summary["reservation_count"]),
        "expired_holder_count": _nonnegative_integer(summary["expired_holder_count"]),
    }
    if projected["expired_holder_count"] > projected["holder_count"]:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    if "description" in summary:
        projected["description"] = _bounded_text(summary["description"], maximum=255)
    if "recovery_guard_armed" in summary:
        armed = summary["recovery_guard_armed"]
        if not isinstance(armed, bool):
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        projected["recovery_guard_armed"] = armed
    return projected


def _validate_board_detail_holder(value: object) -> dict[str, object]:
    holder = _exact_object(
        value,
        {
            "holder_id", "session", "mode", "purpose", "acquired_at", "granted_until",
            "liveness", "expired", "extended_after_expiry",
        },
        {"overstay"},
    )
    mode = holder["mode"]
    liveness = holder["liveness"]
    if mode not in {"exclusive", "shared"} or liveness not in {"alive", "dead", "untracked"}:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    expired = holder["expired"]
    if not isinstance(expired, bool):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    projected = {
        "holder_id": _holder_id(holder["holder_id"]),
        "session": _bounded_text(holder["session"], maximum=255),
        "mode": str(mode),
        "purpose": _bounded_text(holder["purpose"], maximum=255),
        "acquired_at": _timestamp(holder["acquired_at"]),
        "granted_until": _timestamp(holder["granted_until"]),
        "liveness": str(liveness),
        "expired": expired,
        "extended_after_expiry": _nonnegative_integer(holder["extended_after_expiry"]),
    }
    if "overstay" in holder:
        overstay = holder["overstay"]
        if not isinstance(overstay, bool) or overstay != (expired and liveness != "dead"):
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        projected["overstay"] = overstay
    return projected


def _validate_board_reservation(value: object) -> dict[str, object]:
    reservation = _exact_object(
        value,
        {"reservation_id", "session", "mode", "from", "to", "purpose", "consumed_by", "lapsed"},
    )
    mode = reservation["mode"]
    consumed = reservation["consumed_by"]
    if mode not in {"exclusive", "shared"} or (consumed is not None and not isinstance(consumed, str)):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    if not isinstance(reservation["lapsed"], bool):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return {
        "reservation_id": _reservation_id(reservation["reservation_id"]),
        "session": _bounded_text(reservation["session"], maximum=255),
        "mode": str(mode),
        "from": _timestamp(reservation["from"]),
        "to": _timestamp(reservation["to"]),
        "purpose": _bounded_text(reservation["purpose"], maximum=255),
        "consumed_by": None if consumed is None else _holder_id(consumed),
        "lapsed": reservation["lapsed"],
    }


def _validate_board_recovery_guard(value: object) -> dict[str, object]:
    guard = _exact_object(
        value,
        {"transaction_id", "manifest_sha256", "generation", "armed_at",
         "holder_id", "holder_session"},
    )
    # Public guard fields are strings; reject lone surrogates before UTF-8 validation.
    fields = {
        key: _bounded_zod_text(item, maximum=255)
        for key, item in guard.items()
    }
    return {
        "transaction_id": _canonical_id(fields["transaction_id"], RECOVERY_UUID_RE),
        "manifest_sha256": _canonical_id(fields["manifest_sha256"], SHA256_RE),
        "generation": _canonical_id(fields["generation"], RECOVERY_UUID_RE),
        "armed_at": _timestamp(fields["armed_at"]),
        "holder_id": _holder_id(fields["holder_id"]),
        "holder_session": _bounded_text(fields["holder_session"], maximum=255),
    }


def _validate_board_detail(value: object, *, requested_board: str) -> dict[str, object]:
    detail = _exact_object(
        value,
        {"board_id", "interfaces", "holders", "reservations", "truncated"},
        {"description", "recovery_guard"},
    )
    if _board_id(detail["board_id"]) != requested_board:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    holders = detail["holders"]
    reservations = detail["reservations"]
    if not isinstance(holders, list) or len(holders) > 16:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    if not isinstance(reservations, list) or len(reservations) > 12:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    truncated = detail["truncated"]
    if not isinstance(truncated, bool):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    projected: dict[str, object] = {
        "board_id": requested_board,
        "interfaces": _validate_board_interfaces(detail["interfaces"]),
        "holders": [_validate_board_detail_holder(holder) for holder in holders],
        "reservations": [_validate_board_reservation(entry) for entry in reservations],
        "truncated": truncated,
    }
    if "description" in detail:
        projected["description"] = _bounded_text(detail["description"], maximum=255)
    if "recovery_guard" in detail:
        guard = detail["recovery_guard"]
        projected["recovery_guard"] = None if guard is None else _validate_board_recovery_guard(guard)
    return projected


def _validate_board_status_result(value: object, *, request: Sequence[str]) -> dict[str, object]:
    result = _required_object(value, {"boards"})
    boards = result["boards"]
    if not isinstance(boards, list):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    named = len(request) >= 3 and not request[2].startswith("--")
    if named:
        requested_board = _board_id(request[2])
        if set(result) != {"boards"} or len(boards) != 1:
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        return {"boards": [_validate_board_detail(boards[0], requested_board=requested_board)]}
    collection = _exact_object(result, {"boards", "total_boards", "truncated"}, {"next_after"})
    projected_boards = [_validate_board_summary(board) for board in boards]
    identifiers = [str(board["board_id"]) for board in projected_boards]
    if identifiers != sorted(set(identifiers)):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    total = _nonnegative_integer(collection["total_boards"])
    truncated = collection["truncated"]
    if not isinstance(truncated, bool) or total < len(projected_boards):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    next_after = collection.get("next_after")
    if truncated != (next_after is not None):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    if next_after is not None:
        if not projected_boards or _board_id(next_after) != projected_boards[-1]["board_id"]:
            raise LauncherError("CONTROL_OUTPUT_INVALID")
    return {
        "boards": projected_boards,
        "total_boards": total,
        "truncated": truncated,
        **({"next_after": next_after} if next_after is not None else {}),
    }


def _validate_board_holder_summary(value: object, *, requested_board: str) -> dict[str, object]:
    holder = _exact_object(
        value,
        {
            "board_id", "holder_id", "session", "mode", "purpose", "acquired_at",
            "granted_until", "liveness_tracked",
        },
    )
    mode = holder["mode"]
    if _board_id(holder["board_id"]) != requested_board or mode not in {"exclusive", "shared"}:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    if not isinstance(holder["liveness_tracked"], bool):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    return {
        "board_id": requested_board,
        "holder_id": _holder_id(holder["holder_id"]),
        "session": _bounded_text(holder["session"], maximum=255),
        "mode": str(mode),
        "purpose": _bounded_text(holder["purpose"], maximum=255),
        "acquired_at": _timestamp(holder["acquired_at"]),
        "granted_until": _timestamp(holder["granted_until"]),
        "liveness_tracked": holder["liveness_tracked"],
    }


def _validate_board_acquire_result(value: object, *, request: Sequence[str]) -> dict[str, object]:
    result = _exact_object(
        value,
        {"holder", "shortened", "evicted_expired", "cross_session"},
        {"consumed_reservation"},
    )
    if len(request) < 3:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    requested_board = _board_id(request[2])
    if not isinstance(result["shortened"], bool) or not isinstance(result["cross_session"], bool):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    evicted = result["evicted_expired"]
    if not isinstance(evicted, list) or len(evicted) > 16:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    projected: dict[str, object] = {
        "holder": _validate_board_holder_summary(result["holder"], requested_board=requested_board),
        "shortened": result["shortened"],
        "evicted_expired": [_holder_id(holder) for holder in evicted],
        "cross_session": result["cross_session"],
    }
    if "consumed_reservation" in result:
        projected["consumed_reservation"] = _reservation_id(result["consumed_reservation"])
    return projected


def _validate_command_failure_detail(value: object) -> dict[str, object]:
    detail = _exact_object(value, {"command", "exit_code"}, {"stderr_head"})
    command = _bounded_zod_utf8_text(detail["command"], maximum=255)
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in command):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    exit_code = detail["exit_code"]
    if exit_code is not None:
        if isinstance(exit_code, bool):
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        if isinstance(exit_code, float):
            if not math.isfinite(exit_code) or not exit_code.is_integer():
                raise LauncherError("CONTROL_OUTPUT_INVALID")
            exit_code = int(exit_code)
        if (
            not isinstance(exit_code, int)
            or exit_code <= 0
            or exit_code > MAX_SAFE_INTEGER
        ):
            raise LauncherError("CONTROL_OUTPUT_INVALID")
    projected: dict[str, object] = {"command": command, "exit_code": exit_code}
    if "stderr_head" in detail:
        projected["stderr_head"] = _bounded_zod_utf8_text(detail["stderr_head"], maximum=512)
    return projected


def _validate_conflicting_board(value: object) -> dict[str, object]:
    conflict = _exact_object(
        value,
        {"board_id", "mode"},
        {"holder_id", "reservation_id", "purpose", "granted_until", "from", "to"},
    )
    mode = conflict["mode"]
    if mode not in {"exclusive", "shared"}:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    projected: dict[str, object] = {
        "board_id": _board_id(conflict["board_id"]),
        "mode": str(mode),
    }
    if "holder_id" in conflict:
        projected["holder_id"] = _holder_id(conflict["holder_id"])
    if "reservation_id" in conflict:
        projected["reservation_id"] = _reservation_id(conflict["reservation_id"])
    if ("holder_id" in projected) == ("reservation_id" in projected):
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    if "purpose" in conflict:
        projected["purpose"] = _bounded_text(conflict["purpose"], maximum=255)
    for field in ("granted_until", "from", "to"):
        if field in conflict:
            projected[field] = _timestamp(conflict[field])
    return projected


def _validate_error_result(
    value: object,
    *,
    request: Sequence[str],
) -> dict[str, object]:
    error = _required_object(value, {"code"})
    code = error["code"]
    if not isinstance(code, str) or ERROR_CODE_RE.fullmatch(code) is None:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    projected: dict[str, object] = {"code": code}
    if "reason" in error:
        reason = error["reason"]
        if not isinstance(reason, str) or ERROR_REASON_RE.fullmatch(reason) is None:
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        projected["reason"] = reason
    if "detail" in error:
        if code != "COMMAND_FAILED":
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        projected["detail"] = _validate_command_failure_detail(error["detail"])
    if "conflicting_board" in error:
        projected["conflicting_board"] = _validate_conflicting_board(error["conflicting_board"])
    if "conflicting_claim" in error:
        projected["conflicting_claim"] = _validate_conflicting_claim(
            error["conflicting_claim"], request=request,
        )
    if "retained_claim" in error:
        projected["retained_claim"] = _validate_retained_claim(
            error["retained_claim"], request=request,
        )
    if "retained_task" in error:
        projected["retained_task"] = _validate_retained_task(
            error["retained_task"], request=request,
        )
    return projected


def _validated_control_result(result: CommandResult, command: Sequence[str], *, build_host: str) -> ProgramResult:
    if result.returncode not in {0, 1, 2, 4, 75, 78}:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    if result.returncode == 0:
        if result.stderr or not result.stdout:
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        payload = _exact_object(
            _control_json(result.stdout),
            {"command", "result"},
            {"journal_warning", "registration_record_warning"},
        )
        expected = " ".join(command[:2])
        if payload.get("command") != expected:
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        if expected == "preflight":
            projected_result = _validate_preflight_result(payload.get("result"))
        elif expected == "repository register":
            projected_result = _validate_repository_register_result(
                payload.get("result"),
                request=command,
            )
        elif expected == "project register":
            projected_result = _validate_project_register_result(payload.get("result"), request=command)
        elif expected == "portfolio status":
            projected_result = _validate_portfolio_result(payload.get("result"))
        elif expected in {"task start", "task child-start"}:
            projected_result = _validate_task_start_result(
                payload.get("result"),
                build_host=build_host,
                request=command,
            )
            if expected == "task child-start":
                projected_result.pop("latest_handoff", None)
        elif expected == "task finish":
            projected_result = _validate_task_finish_result(payload.get("result"), request=command)
        elif expected.startswith("task ") and expected.split(" ", 1)[1] in TASK_SUBCOMMAND_SET:
            projected_result = _validate_generic_task_result(payload.get("result"))
        elif expected == "board status":
            projected_result = _validate_board_status_result(payload.get("result"), request=command)
        elif expected == "board acquire":
            projected_result = _validate_board_acquire_result(payload.get("result"), request=command)
        else:
            raise LauncherError("CONTROL_OUTPUT_INVALID")
        output = {"command": expected, "result": projected_result, **_output_warnings(payload)}
        return ProgramResult(0, stdout=_json_bytes(output))
    if result.stdout or not result.stderr:
        raise LauncherError("CONTROL_OUTPUT_INVALID")
    payload = _exact_object(
        _control_json(result.stderr),
        {"error"},
        {"journal_warning", "registration_record_warning"},
    )
    validated_error = _validate_error_result(payload.get("error"), request=command)
    output = {
        "error": validated_error,
        **_output_warnings(payload),
    }
    return ProgramResult(result.returncode, stderr=_json_bytes(output))


def _program_result(
    result: CommandResult,
    *,
    command: Sequence[str],
    credentials: Credentials | None,
    protected_paths: Sequence[Path | str],
    build_host: str,
    trusted_checkout_path: Path | str | None = None,
) -> ProgramResult:
    credential_values = (
        []
        if credentials is None
        else [credentials.project, credentials.repository, credentials.notion]
    )
    path_values = [os.fspath(path) for path in protected_paths]

    def uppercase_percent_escapes(value: bytes) -> bytes:
        return re.sub(rb"%[0-9A-Fa-f]{2}", lambda match: match.group(0).upper(), value)

    def encoded_canaries(values: Sequence[str]) -> tuple[set[bytes], set[bytes], set[bytes]]:
        encoded: set[bytes] = set()
        hexadecimal: set[bytes] = set()
        percent: set[bytes] = set()
        for canary in values:
            if not canary:
                continue
            raw = canary.encode("utf-8")
            standard_base64 = base64.b64encode(raw)
            urlsafe_base64 = base64.urlsafe_b64encode(raw)
            full_percent_upper = b"".join(f"%{byte:02X}".encode("ascii") for byte in raw)
            quoted = quote_from_bytes(raw, safe="").encode("ascii")
            quoted_plus = quote_plus(raw, safe="").encode("ascii")

            def lowercase_percent_escapes(value: bytes) -> bytes:
                return re.sub(rb"%[0-9A-Fa-f]{2}", lambda match: match.group(0).lower(), value)

            encoded.update(
                {
                    raw,
                    standard_base64,
                    standard_base64.rstrip(b"="),
                    urlsafe_base64,
                    urlsafe_base64.rstrip(b"="),
                    raw.hex().encode("ascii"),
                    raw.hex().upper().encode("ascii"),
                    full_percent_upper,
                    full_percent_upper.lower(),
                    quoted,
                    lowercase_percent_escapes(quoted),
                    quoted_plus,
                    lowercase_percent_escapes(quoted_plus),
                }
            )
            hexadecimal.add(raw.hex().encode("ascii"))
            percent.update(
                {
                    full_percent_upper,
                    uppercase_percent_escapes(quoted),
                    uppercase_percent_escapes(quoted_plus),
                }
            )
        for collection in (encoded, hexadecimal, percent):
            collection.discard(b"")
        return encoded, hexadecimal, percent

    strict_canaries = encoded_canaries((*credential_values, *path_values))
    checkout_canaries = encoded_canaries(
        [] if trusted_checkout_path is None else [os.fspath(trusted_checkout_path)]
    )
    validated_success: ProgramResult | None = None
    scanned_stdout = result.stdout
    if tuple(command[:2]) == ("repository", "register") and result.returncode == 0:
        try:
            validated_success = _validated_control_result(
                result,
                command,
                build_host=build_host,
            )
            payload = json.loads(result.stdout.decode("utf-8"))
            payload["result"]["slug"] = ""
            scanned_stdout = _json_bytes(payload)
        except (KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError, LauncherError):
            validated_success = None
            scanned_stdout = result.stdout

    def output_surfaces(stdout: bytes) -> tuple[tuple[bytes, ...], tuple[bytes, ...], tuple[bytes, ...]]:
        surfaces = (stdout, result.stderr, stdout + result.stderr, result.stderr + stdout)
        decoded_strings: list[bytes] = []

        def collect_strings(value: object) -> None:
            if isinstance(value, str):
                # Preserve valid neighboring text around escaped lone surrogates;
                # otherwise a JSON-escaped secret in the same string is invisible
                # to the raw-byte scan.
                decoded_strings.append(value.encode("utf-8", errors="surrogatepass"))
            elif isinstance(value, list):
                for item in value:
                    collect_strings(item)
            elif isinstance(value, dict):
                for key, item in value.items():
                    collect_strings(key)
                    collect_strings(item)

        for stream in (stdout, result.stderr):
            try:
                collect_strings(json.loads(stream.decode("utf-8")))
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        scanned = (*surfaces, *decoded_strings)
        compact = tuple(b"".join(surface.split()) for surface in scanned)
        plain = (*scanned, *compact)
        return (
            plain,
            tuple(surface.lower() for surface in plain),
            tuple(uppercase_percent_escapes(surface) for surface in plain),
        )

    def contains_canary(
        canary_sets: tuple[set[bytes], set[bytes], set[bytes]],
        surfaces: tuple[tuple[bytes, ...], tuple[bytes, ...], tuple[bytes, ...]],
    ) -> bool:
        return any(
            canary in surface
            for canaries, candidates in zip(canary_sets, surfaces, strict=True)
            for canary in canaries
            for surface in candidates
        )

    original_surfaces = output_surfaces(result.stdout)
    scanned_surfaces = (
        original_surfaces
        if validated_success is None
        else output_surfaces(scanned_stdout)
    )
    if (
        contains_canary(strict_canaries, original_surfaces)
        or contains_canary(checkout_canaries, scanned_surfaces)
    ):
        return _error_result(LauncherError("SENSITIVE_OUTPUT_REJECTED"))
    if validated_success is not None:
        return validated_success
    try:
        return _validated_control_result(result, command, build_host=build_host)
    except LauncherError:
        return _error_result(LauncherError("CONTROL_OUTPUT_INVALID"))


def run_program(
    argv: Sequence[str],
    *,
    home: Path | None = None,
    environment: Mapping[str, str] | None = None,
    uid: int | None = None,
    command_runner: Callable[..., CommandResult] | None = None,
    tools: HostTools | None = None,
) -> ProgramResult:
    """Run one launcher invocation; injectable parameters are for tests."""

    if list(argv) == ["--contract"]:
        return ProgramResult(0, stdout=_json_bytes(CONTRACT))
    if not _allowed_invocation(argv):
        return _error_result(LauncherError("INVALID_ARGUMENT", returncode=2))

    selected_uid = os.getuid() if uid is None else uid
    source_environment = os.environ if environment is None else environment
    if home is None:
        try:
            selected_home = Path(pwd.getpwuid(selected_uid).pw_dir)
        except KeyError:
            return _error_result(LauncherError("CONFIG_UNSAFE"))
    else:
        selected_home = Path(home)
    runner = run_bounded if command_runner is None else command_runner

    try:
        if tuple(argv) == ("unlock",):
            python = (
                _validated_executable(Path("/usr/bin/python3"), uid=selected_uid)
                if tools is None
                else tools.python
            )
            return _unlock_credential_store(
                runner,
                python,
                _provider_environment(selected_home, source_environment, uid=selected_uid),
            )
        config_path = selected_home / ".config" / "jhw-control" / "control.env"
        config = read_control_config(config_path, uid=selected_uid)
        selected_tools = resolve_host_tools(selected_home, uid=selected_uid) if tools is None else tools
        if _board_invocation(argv):
            board_env = _board_environment(
                selected_home,
                source_environment,
                config,
                uid=selected_uid,
            )
            board_protected_paths: tuple[Path | str, ...] = (
                config_path,
                config["JHW_REGISTRY_DIR"],
                config["JHW_WORKTREE_ROOT"],
                config["JHW_CONTROL_STATE_DIR"],
                *(value for value in (board_env.get("SSH_AUTH_SOCK"),) if value),
            )
            if tuple(argv[:2]) == ("board", "with"):
                try:
                    return ProgramResult(run_streaming(
                        (selected_tools.node, selected_tools.control, *argv),
                        env=board_env,
                    ))
                except CommandStartFailed:
                    raise LauncherError("CONTROL_UNAVAILABLE") from None
            return _program_result(
                _control_call(runner, selected_tools, tuple(argv), board_env),
                command=tuple(argv),
                credentials=None,
                protected_paths=board_protected_paths,
                build_host=config["JHW_BUILD_HOST"],
            )
        provider_env = _provider_environment(selected_home, source_environment, uid=selected_uid)
        keyring_env = _keyring_environment(selected_home, source_environment, uid=selected_uid)
        initial_owner = _probe_credential_store(
            runner,
            selected_tools.python,
            provider_env,
        )
        project, notion = _load_keyring_credentials(runner, selected_tools, keyring_env)
        repository = _load_repository_credential(
            runner,
            selected_tools,
            provider_env,
            owner=config["JHW_GITHUB_OWNER"],
        )
        final_owner = _probe_credential_store(
            runner,
            selected_tools.python,
            provider_env,
        )
        if initial_owner != final_owner:
            raise LauncherError(
                "OS_CREDENTIAL_STORE_CHANGED",
                action=(
                    "restore one user Secret Service session and rerun "
                    "jhw-control-host preflight"
                ),
            )
        if hmac.compare_digest(project, repository):
            raise LauncherError("CREDENTIALS_NOT_SEPARATE")
        credentials = Credentials(project=project, repository=repository, notion=notion)
        child_env = _child_environment(
            selected_home,
            source_environment,
            config,
            credentials,
            uid=selected_uid,
        )
        requested_checkout_paths = tuple(
            value for index, value in enumerate(argv)
            if index and argv[index - 1] == "--repo-path"
        )
        base_protected_paths: tuple[Path | str, ...] = (
            config_path,
            selected_home / ".config" / "gh",
            selected_home / ".local" / "share" / "keyrings",
            config["JHW_REGISTRY_DIR"],
            config["JHW_WORKTREE_ROOT"],
            config["JHW_CONTROL_STATE_DIR"],
            *(value for value in (child_env.get("SSH_AUTH_SOCK"),) if value),
        )
        protected_paths = (*base_protected_paths, *requested_checkout_paths)
        if _requires_preflight(argv):
            preflight = _program_result(
                _control_call(runner, selected_tools, ("preflight",), child_env),
                command=("preflight",),
                credentials=credentials,
                protected_paths=protected_paths,
                build_host=config["JHW_BUILD_HOST"],
            )
            if preflight.returncode != 0:
                return preflight
        trusted_checkout_path = (
            requested_checkout_paths[0]
            if tuple(argv[:2]) == ("repository", "register")
            and len(requested_checkout_paths) == 1
            else None
        )
        return _program_result(
            _control_call(runner, selected_tools, tuple(argv), child_env),
            command=tuple(argv),
            credentials=credentials,
            protected_paths=(
                base_protected_paths
                if trusted_checkout_path is not None
                else protected_paths
            ),
            build_host=config["JHW_BUILD_HOST"],
            trusted_checkout_path=trusted_checkout_path,
        )
    except KeyboardInterrupt:
        return _error_result(LauncherError("COMMAND_ABORTED"))
    except LauncherError as error:
        return _error_result(error)
    except Exception:
        return _error_result(LauncherError("UNEXPECTED", returncode=1))


def main(argv: Sequence[str] | None = None) -> int:
    try:
        result = run_program(sys.argv[1:] if argv is None else argv)
    except KeyboardInterrupt:
        result = _error_result(LauncherError("COMMAND_ABORTED"))
    except LauncherError as error:
        result = _error_result(error)
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
