"""Secure-store-only host launcher contract tests for issue #28."""

from __future__ import annotations

from collections.abc import Callable
import importlib.util
import base64
import io
import json
import os
import pty
import re
import select
import shutil
import socket
import subprocess
import sys
import termios
import threading
import time
from urllib.parse import quote_from_bytes
from pathlib import Path
from types import ModuleType

import pytest


REPO = Path(__file__).parents[1]
SCRIPT = REPO / "scripts" / "jhw-control-host.py"
CONFIG_VALUES = {
    "JHW_REGISTRY_DIR": "/srv/jhw/project-registry",
    "JHW_REGISTRY_REMOTE": "origin",
    "JHW_REGISTRY_BRANCH": "master",
    "JHW_WORKTREE_ROOT": "/srv/jhw/worktrees",
    "JHW_CONTROL_STATE_DIR": "/srv/jhw/state",
    "JHW_BUILD_HOST": "build-1",
    "JHW_GITHUB_OWNER": "jhw7500",
    "JHW_PROJECT_NUMBER": "7",
    "JHW_REGISTRY_REPOSITORY": "jhw7500/project-registry",
    "JHW_PREFLIGHT_PROJECT_ITEM_ID": "PVTI_fixture",
    "JHW_PREFLIGHT_REGISTRY_ISSUE_NUMBER": "1",
}
V4_COMMANDS = [
    "unlock",
    "preflight",
    "portfolio status",
    "task start",
    "task child-start",
    "task contract",
    "task completion-ready",
    "task promote",
    "task status",
    "task handoff",
    "task finish",
    "task recover",
    "task assert-owner",
]
V6_COMMANDS = [
    *V4_COMMANDS,
    "board status",
    "board acquire",
    "board with",
    "repository register",
]
V7_COMMANDS = [
    *V6_COMMANDS,
    "project register",
]
V4_TASK_SUBCOMMANDS = [
    "start", "child-start", "contract", "completion-ready", "promote",
    "status", "handoff", "finish", "recover", "assert-owner",
]
V4_TASK_COMMAND_LINES = [
    '"$HOME/.local/bin/jhw-control-host" task start --resolve-from-checkout true <registration-args>',
    '"$HOME/.local/bin/jhw-control-host" task child-start <child-args>',
    '"$HOME/.local/bin/jhw-control-host" task contract <contract-args>',
    '"$HOME/.local/bin/jhw-control-host" task completion-ready <evidence-args>',
    '"$HOME/.local/bin/jhw-control-host" task promote <promotion-args>',
    '"$HOME/.local/bin/jhw-control-host" task status --task <tsk-id>',
    '"$HOME/.local/bin/jhw-control-host" task handoff --task <tsk-id>',
    '"$HOME/.local/bin/jhw-control-host" task finish --task <tsk-id> --claim <clm-id> --status <completed|handoff|abandoned>',
    '"$HOME/.local/bin/jhw-control-host" task recover --task <tsk-id> --expect <clm-id> --action <status|force-end|takeover|cleanup>',
    '"$HOME/.local/bin/jhw-control-host" task assert-owner --task <tsk-id> --claim <clm-id>',
]
V5_BOARD_COMMAND_LINES = [
    '"$HOME/.local/bin/jhw-control-host" board status [<board-id>]',
    '"$HOME/.local/bin/jhw-control-host" board acquire <board-id> <acquire-args>',
    '"$HOME/.local/bin/jhw-control-host" board with <board-id> <lease-args> -- <command> [args...]',
]
REPOSITORY_REGISTER_REQUEST = (
    "repository", "register",
    "--repo-id", "repo-meta-cts-wlan",
    "--slug", "jhw7500/meta-cts-wlan",
    "--repo-path", "/srv/source/meta-cts-wlan",
    "--allow-public", "true",
)
REPOSITORY_REGISTER_RESULT = {
    "repo_id": "repo-meta-cts-wlan",
    "slug": "jhw7500/meta-cts-wlan",
    "allow_public": True,
    "created": True,
}
PROJECT_REGISTER_REQUEST = (
    "project", "register",
    "--title", "Claude Config",
    "--repo-id", "repo-claude-config",
    "--project", "prj-claude-config",
    "--health", "on-track",
    "--objective", "Maintain the secure launcher contract",
    "--repo-id", "repo-meta-cts-wlan",
    "--priority", "P1",
    "--next-action", "wait:deploy-launcher-v7",
    "--status", "proposed",
    "--last-reviewed", "2026-12-20",
)
PROJECT_REGISTER_RESULT = {
    "project_id": "prj-claude-config",
    # The producer treats node IDs as opaque bounded strings.
    "project_item_id": "PVTI:project+record",
    "source_node_id": "DI:project/record",
}
V4_PRODUCER_ROLLOUT = (
    "`producer merge → install.sh 재실행 → clean-shell --contract/preflight\n"
    "→ jhw-notion Task skill host-only 전환 → approved real Task migration`"
)
V4_COORDINATE_POLICY = (
    "workflow 분기에 필요한 `conflicting_claim`은\n"
    "`task_id`, `claim_id`, `host`, `branch`, `worktree_ref`, `started_at` 여섯 coordinate만 남깁니다.\n"
    "`retained_claim`, `retained_task`도 각 canonical coordinate만 남기고 그 밖의 detail은 폐기합니다."
)


def load_launcher() -> ModuleType:
    assert SCRIPT.is_file(), "launcher implementation is missing"
    spec = importlib.util.spec_from_file_location("jhw_control_host", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def launcher() -> ModuleType:
    return load_launcher()


@pytest.fixture(autouse=True)
def isolate_launcher_session_bus_from_host(
    launcher: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., dict[str, str]]:
    production_session_bus_environment = launcher._session_bus_environment

    def deterministic_session_bus(*, uid: int) -> dict[str, str]:
        runtime = f"/run/user/{uid}"
        return {
            "XDG_RUNTIME_DIR": runtime,
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus",
        }

    monkeypatch.setattr(
        launcher,
        "_session_bus_environment",
        deterministic_session_bus,
    )
    return production_session_bus_environment


@pytest.fixture
def unlock_helper_namespace(
    launcher: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, object]:
    class FakeVariant:
        def __init__(self, signature: str, value) -> None:
            self.signature = signature
            self.value = value

        def unpack(self):
            if self.signature == "(oayays)":
                session, parameters, value, content_type = self.value
                return session, list(parameters), list(value), content_type

            def unpack_value(value):
                return value.unpack() if isinstance(value, FakeVariant) else value

            if isinstance(self.value, tuple):
                return tuple(unpack_value(value) for value in self.value)
            return self.value

    class FakeVariantType:
        @staticmethod
        def new(signature: str) -> str:
            return signature

    class FakeDBusCallFlags:
        NO_AUTO_START = 1

    class FakeDBusConnectionFlags:
        AUTHENTICATION_CLIENT = 1
        MESSAGE_BUS_CONNECTION = 2

    class FakeGio:
        DBusCallFlags = FakeDBusCallFlags
        DBusConnectionFlags = FakeDBusConnectionFlags

    class FakeGLib:
        Variant = FakeVariant
        VariantType = FakeVariantType

    gi = ModuleType("gi")
    repository = ModuleType("gi.repository")
    repository.Gio = FakeGio
    repository.GLib = FakeGLib
    gi.repository = repository
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)

    namespace: dict[str, object] = {"__name__": "jhw_control_unlock_test"}
    exec(launcher.UNLOCK_HELPER, namespace)
    return namespace


def write_config(home: Path, values: dict[str, str] | None = None) -> Path:
    path = home / ".config" / "jhw-control" / "control.env"
    path.parent.mkdir(parents=True, exist_ok=True)
    selected = CONFIG_VALUES if values is None else values
    path.write_text(
        "# non-secret host coordinates\n"
        + "".join(f"export {key}={value}\n" for key, value in selected.items()),
        encoding="utf-8",
    )
    path.chmod(0o600)
    return path


def test_launcher_exists() -> None:
    assert SCRIPT.is_file()
    assert os.access(SCRIPT, os.X_OK)
    assert SCRIPT.read_bytes().splitlines()[0] == b"#!/usr/bin/python3 -I"


def test_executable_startup_ignores_path_and_python_poison(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    path_marker = tmp_path / "path-poison-ran"
    fake_python = fake_bin / "python3"
    fake_python.write_text(
        f"#!/bin/sh\n: > '{path_marker}'\nexit 91\n",
        encoding="utf-8",
    )
    fake_python.chmod(0o755)

    poison_modules = tmp_path / "poison-modules"
    poison_modules.mkdir()
    module_marker = tmp_path / "module-poison-ran"
    (poison_modules / "json.py").write_text(
        f"from pathlib import Path\nPath({str(module_marker)!r}).touch()\n",
        encoding="utf-8",
    )

    path_result = subprocess.run(
        ["/usr/bin/env", "-i", f"PATH={fake_bin}", str(SCRIPT), "--contract"],
        text=True,
        capture_output=True,
        check=False,
    )
    module_result = subprocess.run(
        [
            "/usr/bin/env",
            "-i",
            "PATH=/usr/bin:/bin",
            f"PYTHONPATH={poison_modules}",
            "PYTHONHOME=/definitely-not-a-python-home",
            str(SCRIPT),
            "--contract",
        ],
        text=True,
        capture_output=True,
        check=False,
    )

    assert path_result.returncode == 0, path_result.stderr
    assert module_result.returncode == 0, module_result.stderr
    assert json.loads(path_result.stdout)["version"] == 7
    assert json.loads(module_result.stdout)["version"] == 7
    assert json.loads(path_result.stdout)["commands"] == V7_COMMANDS
    assert json.loads(module_result.stdout)["commands"] == V7_COMMANDS
    assert not path_marker.exists()
    assert not module_marker.exists()


def test_contract_needs_no_config_or_provider_and_is_path_free(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    def unexpected_runner(*_args, **_kwargs):
        raise AssertionError("contract must not start a provider or child")

    result = launcher.run_program(
        ["--contract"],
        home=tmp_path / "missing-home",
        environment={"GH_TOKEN": "ambient-must-not-appear"},
        uid=os.getuid(),
        command_runner=unexpected_runner,
    )

    assert result.returncode == 0
    assert result.stderr == b""
    payload = json.loads(result.stdout)
    assert payload == {
        "commands": V7_COMMANDS,
        "credential_policy": "secure-store-only",
        "name": "jhw-control-host",
        "version": 7,
    }
    assert str(tmp_path).encode() not in result.stdout
    assert b"ambient-must-not-appear" not in result.stdout


@pytest.mark.parametrize("subcommand", V4_TASK_SUBCOMMANDS)
def test_v4_task_inventory_is_allowlisted(subcommand: str, launcher: ModuleType) -> None:
    assert launcher._allowed_invocation(["task", subcommand]) is True


@pytest.mark.parametrize(
    "argv",
    [
        ["task"],
        ["task", "cancel"],
        ["task", "switch"],
        ["task", "start-extra"],
        ["portfolio", "export"],
    ],
)
def test_outside_v4_inventory_is_rejected_before_config_or_provider(
    launcher: ModuleType,
    tmp_path: Path,
    argv: list[str],
) -> None:
    def unexpected_runner(*_args, **_kwargs):
        raise AssertionError("rejected command must not read a provider or run a child")

    result = launcher.run_program(
        argv,
        home=tmp_path / "missing-home",
        environment={"GH_TOKEN": "ambient-must-not-appear"},
        uid=os.getuid(),
        command_runner=unexpected_runner,
    )

    assert result.returncode == 2
    assert json.loads(result.stderr) == {"error": {"code": "INVALID_ARGUMENT"}}


@pytest.mark.parametrize(
    "argv",
    [
        REPOSITORY_REGISTER_REQUEST,
        REPOSITORY_REGISTER_REQUEST[:-2],
    ],
)
def test_repository_register_exact_invocations_are_allowlisted(
    launcher: ModuleType,
    argv: tuple[str, ...],
) -> None:
    assert launcher._allowed_invocation(argv) is True


@pytest.mark.parametrize(
    "argv",
    [
        ("repository", "register"),
        (*REPOSITORY_REGISTER_REQUEST[:-2], "--allow-public", "yes"),
        (*REPOSITORY_REGISTER_REQUEST[:2], "--slug", *REPOSITORY_REGISTER_REQUEST[3:]),
        (*REPOSITORY_REGISTER_REQUEST[:7], "relative/path", *REPOSITORY_REGISTER_REQUEST[8:]),
        (*REPOSITORY_REGISTER_REQUEST[:7], "/bad/\udcff/path", *REPOSITORY_REGISTER_REQUEST[8:]),
        (*REPOSITORY_REGISTER_REQUEST, "--extra", "value"),
    ],
)
def test_repository_register_rejects_noncanonical_invocations(
    launcher: ModuleType,
    argv: tuple[str, ...],
) -> None:
    assert launcher._allowed_invocation(argv) is False


def test_repository_register_non_utf8_path_returns_stable_invalid_argument(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    argv = [
        *REPOSITORY_REGISTER_REQUEST[:7],
        "/bad/\udcff/path",
        *REPOSITORY_REGISTER_REQUEST[8:],
    ]

    result = launcher.run_program(
        argv,
        home=tmp_path / "missing-home",
        environment={"GH_TOKEN": "ambient-must-not-appear"},
        uid=os.getuid(),
        command_runner=lambda *_args, **_kwargs: pytest.fail(
            "invalid argv must be rejected before providers"
        ),
    )

    assert result.returncode == 2
    assert not result.stdout
    assert json.loads(result.stderr) == {"error": {"code": "INVALID_ARGUMENT"}}


@pytest.mark.parametrize(
    "argv",
    [
        PROJECT_REGISTER_REQUEST,
        (*PROJECT_REGISTER_REQUEST[:12], *PROJECT_REGISTER_REQUEST[14:]),
        (
            *PROJECT_REGISTER_REQUEST,
            *(value for index in range(62) for value in ("--repo-id", f"repo-extra-{index}")),
        ),
    ],
    ids=["arbitrary-order", "one-repository", "64-repositories"],
)
def test_project_register_accepts_approved_argument_boundaries(
    launcher: ModuleType,
    argv: tuple[str, ...],
) -> None:
    assert launcher._allowed_invocation(argv) is True


@pytest.mark.parametrize(
    "argv",
    [
        ("project", "register"),
        PROJECT_REGISTER_REQUEST[:-2],
        (*PROJECT_REGISTER_REQUEST, "--unexpected", "value"),
        (*PROJECT_REGISTER_REQUEST, "--title", "duplicate"),
        (*PROJECT_REGISTER_REQUEST, "--repo-id", "repo-claude-config"),
        (
            *PROJECT_REGISTER_REQUEST,
            *(value for index in range(63) for value in ("--repo-id", f"repo-extra-{index}")),
        ),
        tuple("" if value == "Claude Config" else value for value in PROJECT_REGISTER_REQUEST),
        tuple("   " if value == "Claude Config" else value for value in PROJECT_REGISTER_REQUEST),
        tuple("\t" if value == "Maintain the secure launcher contract" else value for value in PROJECT_REGISTER_REQUEST),
        tuple("bad project" if value == "prj-claude-config" else value for value in PROJECT_REGISTER_REQUEST),
        tuple("urgent" if value == "P1" else value for value in PROJECT_REGISTER_REQUEST),
        tuple("waiting" if value == "wait:deploy-launcher-v7" else value for value in PROJECT_REGISTER_REQUEST),
        tuple("active" if value == "proposed" else value for value in PROJECT_REGISTER_REQUEST),
        tuple("2026-02-30" if value == "2026-12-20" else value for value in PROJECT_REGISTER_REQUEST),
        tuple("0000-01-01" if value == "2026-12-20" else value for value in PROJECT_REGISTER_REQUEST),
    ],
    ids=[
        "no-fields", "missing-field", "unknown-field", "duplicate-scalar", "duplicate-repo",
        "too-many-repos", "empty-title", "blank-title", "blank-objective", "invalid-project", "invalid-priority",
        "invalid-next-action", "active-with-wait-action", "invalid-date", "year-0000",
    ],
)
def test_project_register_rejects_unapproved_or_invalid_arguments_before_providers(
    launcher: ModuleType,
    tmp_path: Path,
    argv: tuple[str, ...],
) -> None:
    assert launcher._allowed_invocation(argv) is False

    result = launcher.run_program(
        argv,
        home=tmp_path / "missing-home",
        environment={"GH_TOKEN": "ambient-must-not-appear"},
        uid=os.getuid(),
        command_runner=lambda *_args, **_kwargs: pytest.fail(
            "invalid project registration must be rejected before providers"
        ),
    )

    assert result.returncode == 2
    assert not result.stdout
    assert json.loads(result.stderr) == {"error": {"code": "INVALID_ARGUMENT"}}


@pytest.mark.parametrize(
    ("title", "expected"),
    [("😀" * 128, True), ("😀" * 129, False)],
    ids=["utf16-limit", "over-utf16-limit"],
)
def test_project_register_title_matches_upstream_utf16_limit(
    launcher: ModuleType,
    title: str,
    expected: bool,
) -> None:
    argv = tuple(title if value == "Claude Config" else value for value in PROJECT_REGISTER_REQUEST)

    assert launcher._allowed_invocation(argv) is expected


def _portfolio_page(argv: tuple[str, ...]) -> dict[str, object]:
    """The first page jhw-notion prints for this Project beside 40 repositories."""
    pairs = list(zip(argv[2::2], argv[3::2]))
    field = dict(pairs)
    repo_ids = [value for flag, value in pairs if flag == "--repo-id"]
    row = [
        field["--project"], field["--title"], field["--objective"], ", ".join(repo_ids), field["--status"],
        field["--health"], field["--next-action"], field["--last-reviewed"], "STALE",
    ]
    repositories = [
        {"repo_id": f"repo-project-control-{index:02}", "slug": f"jhw7500/project-control-{index:02}", "allow_public": False}
        for index in range(40)
    ]
    lines = [
        "# Portfolio", "", "Page: page-1 · Total: 99", "", "## P1", "",
        "Project ID | Title | Objective | Repositories | Status | Health | Next Action | Last Reviewed | Warning",
        "--- | --- | --- | --- | --- | --- | --- | --- | ---",
        " | ".join(cell.replace("|", "\\|") for cell in row),
        "", "## Repositories", "", "Repo ID | Slug | Public Opt-In", "--- | --- | ---",
        *(f"{item['repo_id']} | {item['slug']} | no" for item in repositories), "", "Next Page: page-2", "",
    ]
    item = {
        "project_item_id": "PVTI_lAHOABCDEF4A1234567zgABCDEF", "source_node_id": "DI_lAHOABCDEF4A1234567zgABCDEF",
        "project_id": field["--project"], "title": field["--title"], "objective": field["--objective"],
        "repo_ids": repo_ids, "stale": True,
        "fields": {
            "status": field["--status"], "priority": field["--priority"], "health": field["--health"],
            "next_action": field["--next-action"], "last_reviewed": field["--last-reviewed"],
        },
    }
    return {
        "page_id": "page-1", "markdown": "\n".join(lines), "items": [item], "repositories": repositories,
        "truncated": True, "total_items": 99, "next_page_id": "page-2",
    }


@pytest.mark.parametrize("letter", ["a", "가", "|", '"'], ids=["ascii", "korean", "pipe", "quote"])
def test_largest_accepted_project_still_fits_one_portfolio_page(launcher: ModuleType, letter: str) -> None:
    def request(length: int) -> tuple[str, ...]:
        objective = "Maintain the secure launcher contract"
        return tuple(letter * length if value == objective else value for value in PROJECT_REGISTER_REQUEST)

    largest = max(length for length in range(1, 4097) if launcher._allowed_invocation(request(length)))
    page = _portfolio_page(request(largest))
    printed = json.dumps({"command": "portfolio status", "result": page}, ensure_ascii=False, separators=(",", ":")) + "\n"

    # jhw-notion keeps 256 bytes of the shared cap for its journal warning.
    assert len(printed.encode("utf-8")) <= launcher.MAX_CONTROL_OUTPUT_BYTES - 256
    assert launcher._validate_portfolio_result(page)["total_items"] == 99
    assert largest >= 600


def test_reads_exact_literal_control_config(launcher: ModuleType, tmp_path: Path) -> None:
    path = write_config(tmp_path)

    assert launcher.read_control_config(path, uid=os.getuid()) == CONFIG_VALUES


@pytest.mark.parametrize("unsafe", ["missing", "mode", "symlink", "hardlink", "owner"])
def test_rejects_unsafe_control_config(
    launcher: ModuleType,
    tmp_path: Path,
    unsafe: str,
) -> None:
    path = tmp_path / ".config" / "jhw-control" / "control.env"
    expected_uid = os.getuid()
    if unsafe != "missing":
        real = write_config(tmp_path)
        if unsafe == "mode":
            real.chmod(0o640)
        elif unsafe == "symlink":
            target = tmp_path / "real-control.env"
            real.replace(target)
            real.symlink_to(target)
        elif unsafe == "hardlink":
            os.link(real, tmp_path / "control-copy.env")
        elif unsafe == "owner":
            expected_uid += 1

    with pytest.raises(launcher.LauncherError) as caught:
        launcher.read_control_config(path, uid=expected_uid)

    assert caught.value.code == "CONFIG_UNSAFE"
    assert str(path) not in str(caught.value)


def test_config_read_is_pinned_to_open_descriptor(
    launcher: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = write_config(tmp_path)
    original = path.read_bytes()
    replacement_values = dict(CONFIG_VALUES, JHW_BUILD_HOST="replacement")
    replacement = tmp_path / "replacement.env"
    replacement.write_text(
        "".join(f"export {key}={value}\n" for key, value in replacement_values.items()),
        encoding="utf-8",
    )
    replacement.chmod(0o600)
    real_read = launcher.os.read
    replaced = False

    def replace_then_read(descriptor: int, size: int) -> bytes:
        nonlocal replaced
        if not replaced:
            os.replace(replacement, path)
            replaced = True
        return real_read(descriptor, size)

    monkeypatch.setattr(launcher.os, "read", replace_then_read)

    assert launcher.read_control_config(path, uid=os.getuid()) == launcher.parse_control_config(original)


@pytest.mark.parametrize(
    "payload",
    [
        b"export JHW_REGISTRY_DIR=$(touch /tmp/marker)\n",
        b"export JHW_REGISTRY_DIR=${HOME}/registry\n",
        b"export JHW_REGISTRY_DIR='/srv/registry'\n",
        b"export GH_PROJECT_TOKEN=plaintext\n",
        b"export UNKNOWN_SETTING=value\n",
        b"export JHW_REGISTRY_DIR=/one\nexport JHW_REGISTRY_DIR=/two\n",
        b"export JHW_REGISTRY_DIR=/srv/registry\x00suffix\n",
        b"export JHW_REGISTRY_DIR=\xff\n",
    ],
)
def test_rejects_nonliteral_unknown_duplicate_or_secret_config(
    launcher: ModuleType,
    payload: bytes,
) -> None:
    with pytest.raises(launcher.LauncherError) as caught:
        launcher.parse_control_config(payload)

    assert caught.value.code == "CONFIG_INVALID"


def test_rejects_incomplete_or_oversized_config(launcher: ModuleType) -> None:
    with pytest.raises(launcher.LauncherError) as incomplete:
        launcher.parse_control_config(b"export JHW_REGISTRY_DIR=/srv/registry\n")
    with pytest.raises(launcher.LauncherError) as oversized:
        launcher.parse_control_config(b"#" * (launcher.MAX_CONFIG_BYTES + 1))

    assert incomplete.value.code == "CONFIG_INVALID"
    assert oversized.value.code == "CONFIG_UNSAFE"


PROJECT_TOKEN = "project-token-1234567890"
REPOSITORY_TOKEN = "repository-token-1234567890"
NOTION_TOKEN = "notion-token-1234567890"
TASK_ID = "tsk-0198aabb-ccdd-7eef-8abc-0123456789ab"
CLAIM_ID = "clm-0198aabb-ccdd-7eef-8abc-0123456789ab"
WORKTREE_REF = "wt-0123456789ab-issue-28"
TASK_BRANCH = "task/0123456789ab-issue-28"
OTHER_TASK_ID = "tsk-0198aabb-ccdd-7eef-8abc-fedcba987654"
OTHER_CLAIM_ID = "clm-0198aabb-ccdd-7eef-8abc-fedcba987654"
OTHER_WORKTREE_REF = "wt-fedcba987654-issue-29"
OTHER_TASK_BRANCH = "task/fedcba987654-issue-29"
FINISH_REQUEST = (
    "task", "finish", "--task", TASK_ID, "--claim", CLAIM_ID,
    "--status", "handoff", "--validation", "pytest: pass",
)
FINISH_RESULT = {
    "task_id": TASK_ID,
    "claim_id": CLAIM_ID,
    "status": "handoff",
    "released_at": "2026-08-26T00:00:00Z",
    "worktree_removed": False,
    "handoff_pointer": f"handoffs/{TASK_ID}/{CLAIM_ID}.md",
}
GENERIC_TASK_SUCCESSES = [
    (("task", "contract", "--task", TASK_ID), {"task": {"task_id": TASK_ID}, "future_safe": True}),
    (("task", "completion-ready", "--task", TASK_ID, "--claim", CLAIM_ID), {"task_id": TASK_ID, "claim_id": CLAIM_ID, "recorded_at": "2026-08-27T00:00:00Z"}),
    (("task", "promote", "--task", TASK_ID), {"task": {"task_id": TASK_ID, "kind": "formal"}}),
    (("task", "status", "--task", TASK_ID), {"task": {"task_id": TASK_ID}, "claim": None}),
    (("task", "handoff", "--task", TASK_ID), {"handoff_pointer": f"handoffs/{TASK_ID}/{CLAIM_ID}.md", "truncated": False}),
    (("task", "recover", "--task", TASK_ID, "--expect", CLAIM_ID, "--action", "status"), {"kind": "status", "task_id": TASK_ID, "claim_id": CLAIM_ID}),
    (("task", "assert-owner", "--task", TASK_ID, "--claim", CLAIM_ID), {"owned": True, "claim": {"task_id": TASK_ID, "claim_id": CLAIM_ID}}),
]
UNLOCK_PRIVATE_XML = """\
<node>
  <interface name="org.gnome.keyring.InternalUnsupportedGuiltRiddenInterface">
    <method name="UnlockWithMasterPassword">
      <arg name="collection" type="o" direction="in"/>
      <arg name="secret" type="(oayays)" direction="in"/>
    </method>
  </interface>
</node>
"""
PREFLIGHT_OUTPUT = (
    b'{"command":"preflight","result":{"status":"ready","checks":'
    b'{"credentials":"ok","authority":"ok","notion_guard":"ok","project":"ok",'
    b'"registry_repository":"ok","registry_issue":"ok","registry_git":"ok"}}}\n'
)
PORTFOLIO_OUTPUT = (
    b'{"command":"portfolio status","result":{"page_id":"page-1","markdown":"ready",'
    b'"items":[],"repositories":[],"truncated":false,"total_items":0}}\n'
)
PORTFOLIO_PROJECTED = (
    b'{"command":"portfolio status","result":{"page_id":"page-1","items":[],'
    b'"repositories":[],"truncated":false,"total_items":0}}\n'
)


def portfolio_contract_payload(
    *,
    project_item_id: str = "PVTI_fixture",
    source_node_id: str = "I_fixture",
    slug: str | None = None,
) -> dict[str, object]:
    repositories = [] if slug is None else [
        {"repo_id": "repo-claude-config", "slug": slug, "allow_public": False}
    ]
    return {
        "command": "portfolio status",
        "result": {
            "page_id": "page-1",
            "markdown": "ready",
            "items": [
                {
                    "project_item_id": project_item_id,
                    "source_node_id": source_node_id,
                    "project_id": "prj-claude-config",
                    "title": "Project",
                    "objective": "Objective",
                    "repo_ids": ["repo-claude-config"],
                    "fields": {
                        "status": "active",
                        "priority": "P1",
                        "health": "on-track",
                        "next_action": f"task:{TASK_ID}",
                        "last_reviewed": "2026-08-26",
                    },
                    "stale": False,
                }
            ],
            "repositories": repositories,
            "truncated": False,
            "total_items": 1,
        },
    }


def fake_tools(launcher: ModuleType):
    return launcher.HostTools(
        python="/trusted/python3",
        gh="/trusted/gh",
        node="/trusted/node",
        control="/trusted/jhw-control",
    )


class FakeCommandRunner:
    def __init__(self, launcher: ModuleType) -> None:
        self.launcher = launcher
        self.tools = fake_tools(launcher)
        self.calls: list[dict[str, object]] = []
        self.probe_results: list[object] = [
            launcher.CommandResult(
                0,
                b'{"owner":":1.44","status":"unlocked"}\n',
                b"",
            ),
            launcher.CommandResult(
                0,
                b'{"owner":":1.44","status":"unlocked"}\n',
                b"",
            ),
        ]
        self.probe_index = 0
        self.keyring_result = launcher.CommandResult(
            0,
            json.dumps(
                {
                    "backend": "keyring.backends.SecretService.Keyring",
                    "notion": NOTION_TOKEN,
                    "project": PROJECT_TOKEN,
                }
            ).encode(),
            b"",
        )
        self.unlock_result = launcher.CommandResult(
            0,
            b'{"status":"unlocked"}\n',
            b"",
        )
        self.gh_result = launcher.CommandResult(
            0,
            json.dumps(
                {
                    "hosts": {
                        "github.com": [
                            {
                                "active": True,
                                "host": "github.com",
                                "login": "jhw7500",
                                "state": "success",
                                "token": REPOSITORY_TOKEN,
                                "tokenSource": "keyring",
                            }
                        ]
                    }
                }
            ).encode(),
            b"",
        )
        self.control_results: dict[tuple[str, ...], object] = {
            ("preflight",): launcher.CommandResult(
                0,
                PREFLIGHT_OUTPUT,
                b"",
            ),
            ("portfolio", "status", "--project", "prj-claude-config"): launcher.CommandResult(
                0,
                PORTFOLIO_OUTPUT,
                b"",
            ),
            REPOSITORY_REGISTER_REQUEST: launcher.CommandResult(
                0,
                json.dumps(
                    {
                        "command": "repository register",
                        "result": REPOSITORY_REGISTER_RESULT,
                    },
                    separators=(",", ":"),
                ).encode() + b"\n",
                b"",
            ),
            PROJECT_REGISTER_REQUEST: launcher.CommandResult(
                0,
                json.dumps(
                    {
                        "command": "project register",
                        "result": PROJECT_REGISTER_RESULT,
                    },
                    separators=(",", ":"),
                ).encode() + b"\n",
                b"",
            ),
            ("task", "start", "--issue", "https://example.test/issues/28"): launcher.CommandResult(
                0,
                json.dumps(
                    {
                        "command": "task start",
                        "result": {
                            "task": {
                                "task_id": TASK_ID,
                                "kind": "formal",
                                "project_id": "prj-claude-config",
                                "repo_id": "repo-claude-config",
                            },
                            "claim": {
                                "task_id": TASK_ID,
                                "claim_id": CLAIM_ID,
                                "project_id": "prj-claude-config",
                                "repo_id": "repo-claude-config",
                                "host": "build-1",
                                "branch": TASK_BRANCH,
                                "worktree_ref": WORKTREE_REF,
                                "started_at": "2026-08-26T00:00:00.000Z",
                            },
                            "branch": TASK_BRANCH,
                            "worktree_ref": WORKTREE_REF,
                            "reused": False,
                        },
                    },
                    separators=(",", ":"),
                ).encode()
                + b"\n",
                b"",
            ),
        }

    def __call__(
        self,
        argv,
        *,
        env,
        timeout_seconds,
        max_output_bytes,
        tty_input=False,
    ):
        command = tuple(argv)
        self.calls.append(
            {
                "argv": command,
                "env": dict(env),
                "timeout_seconds": timeout_seconds,
                "max_output_bytes": max_output_bytes,
                "tty_input": tty_input,
            }
        )
        if (
            command[0] == self.tools.python
            and len(command) == 4
            and command[1:3] == ("-I", "-c")
            and command[3] == getattr(self.launcher, "UNLOCK_HELPER", None)
        ):
            result = self.unlock_result
        elif command == (
            self.tools.python,
            "-I",
            "-c",
            getattr(self.launcher, "UNLOCK_HELPER", None),
            "probe",
        ):
            index = min(self.probe_index, len(self.probe_results) - 1)
            result = self.probe_results[index]
            self.probe_index += 1
        elif command == (
            self.tools.python,
            "-I",
            "-c",
            getattr(self.launcher, "KEYRING_HELPER", None),
        ):
            result = self.keyring_result
        elif command[0] == self.tools.gh:
            result = self.gh_result
        elif command[:2] == (self.tools.node, self.tools.control):
            result = self.control_results[command[2:]]
        else:
            raise AssertionError(f"unexpected command: {command!r}")
        if isinstance(result, BaseException):
            raise result
        return result


def task_success(
    launcher: ModuleType,
    command: tuple[str, ...],
    result: dict[str, object],
):
    return launcher.CommandResult(
        0,
        json.dumps(
            {"command": " ".join(command[:2]), "result": result},
            separators=(",", ":"),
        ).encode() + b"\n",
        b"",
    )


def run_secure(
    launcher: ModuleType,
    tmp_path: Path,
    argv: list[str],
    runner: FakeCommandRunner,
    environment: dict[str, str] | None = None,
):
    write_config(tmp_path)
    poisoned = {
        "HOME": "/attacker/home",
        "PATH": "/attacker/bin",
        "PYTHONPATH": "/attacker/python",
        "PYTHONHOME": "/attacker/python-home",
        "NODE_OPTIONS": "--require=/attacker/preload.js",
        "NODE_PATH": "/attacker/node",
        "LD_PRELOAD": "/attacker/preload.so",
        "BASH_ENV": "/attacker/bash-env",
        "ENV": "/attacker/sh-env",
        "GIT_ASKPASS": "/attacker/askpass",
        "GH_CONFIG_DIR": "/attacker/gh",
        "GH_HOST": "attacker.test",
        "GH_TOKEN": "ambient-gh-token",
        "GITHUB_TOKEN": "ambient-github-token",
        "GH_PROJECT_TOKEN": "ambient-project-token",
        "GH_REPO_TOKEN": "ambient-repository-token",
        "NOTION_API_KEY": "ambient-notion-token",
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{os.getuid()}/bus",
        "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}",
        "LANG": "C.UTF-8",
    }
    if environment:
        poisoned.update(environment)
    return launcher.run_program(
        argv,
        home=tmp_path,
        environment=poisoned,
        uid=os.getuid(),
        command_runner=runner,
        tools=runner.tools,
    )


def test_unlock_is_early_isolated_and_auto_discovers_the_user_bus(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    poisoned = {
        "GH_TOKEN": "ambient-gh-token",
        "GH_PROJECT_TOKEN": "ambient-project-token",
        "GH_REPO_TOKEN": "ambient-repository-token",
        "NOTION_API_KEY": "ambient-notion-token",
        "PYTHONPATH": "/attacker/python",
        "LANG": "C.UTF-8",
    }

    result = launcher.run_program(
        ["unlock"],
        home=tmp_path / "missing-home",
        environment=poisoned,
        uid=os.getuid(),
        command_runner=runner,
        tools=runner.tools,
    )

    assert result == launcher.ProgramResult(
        0,
        b'{"command":"unlock","result":{"status":"unlocked"}}\n',
        b"",
    )
    assert len(runner.calls) == 1
    call = runner.calls[0]
    assert call["argv"] == (runner.tools.python, "-I", "-c", launcher.UNLOCK_HELPER)
    assert call["tty_input"] is True
    assert call["env"]["XDG_RUNTIME_DIR"] == f"/run/user/{os.getuid()}"
    assert call["env"]["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path=/run/user/{os.getuid()}/bus"
    serialized = repr(call).encode() + result.stdout + result.stderr
    for secret in poisoned.values():
        if "token" in secret:
            assert secret.encode() not in serialized
    assert not (tmp_path / "missing-home" / ".config").exists()


def test_clean_preflight_ignores_alternate_tmux_bus_for_all_providers(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    write_config(tmp_path)

    result = launcher.run_program(
        ["preflight"],
        home=tmp_path,
        environment={
            "LANG": "C.UTF-8",
            "XDG_RUNTIME_DIR": "/tmp/tmux-runtime",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/tmux-runtime/bus",
        },
        uid=os.getuid(),
        command_runner=runner,
        tools=runner.tools,
    )

    assert result.returncode == 0
    for call in runner.calls[:4]:
        assert call["env"]["XDG_RUNTIME_DIR"] == f"/run/user/{os.getuid()}"
        assert call["env"]["DBUS_SESSION_BUS_ADDRESS"] == (
            f"unix:path=/run/user/{os.getuid()}/bus"
        )


def test_fake_runner_preflight_does_not_require_a_host_session_bus(
    launcher: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject_host_session_bus(*_args, **_kwargs):
        raise AssertionError("fake-runner tests must not inspect the host session bus")

    monkeypatch.setattr(launcher, "_validated_session_bus", reject_host_session_bus)
    runner = FakeCommandRunner(launcher)

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 0


def test_session_bus_environment_validates_and_derives_canonical_coordinates(
    launcher: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    isolate_launcher_session_bus_from_host: Callable[..., dict[str, str]],
) -> None:
    expected_uid = 1234
    expected_runtime = Path("/run/user/1234")
    expected_bus = expected_runtime / "bus"
    validations: list[tuple[Path, int]] = []

    def validated_session_bus(runtime: Path, *, uid: int) -> Path:
        validations.append((runtime, uid))
        return expected_bus

    monkeypatch.setattr(launcher, "_validated_session_bus", validated_session_bus)

    assert isolate_launcher_session_bus_from_host(uid=expected_uid) == {
        "XDG_RUNTIME_DIR": "/run/user/1234",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1234/bus",
    }
    assert validations == [(expected_runtime, expected_uid)]


def test_credential_store_probe_reports_owner_and_lock_state_without_prompt(
    unlock_helper_namespace: dict[str, object],
) -> None:
    namespace = unlock_helper_namespace
    inspect = namespace.get("inspect_credential_store")
    assert callable(inspect)
    GLib = namespace["GLib"]

    class Connection:
        def __init__(self) -> None:
            self.methods: list[str] = []

        def call_sync(
            self,
            _destination,
            _path,
            _interface,
            method,
            _parameters,
            _reply_type,
            flags,
            _timeout,
            _cancellable,
        ):
            self.methods.append(method)
            assert flags == namespace["NO_AUTO_START"]
            return {
                "GetNameOwner": GLib.Variant("(s)", (":1.44",)),
                "Introspect": GLib.Variant("(s)", (UNLOCK_PRIVATE_XML,)),
                "ReadAlias": GLib.Variant(
                    "(o)",
                    ("/org/freedesktop/secrets/collection/login",),
                ),
                "Get": GLib.Variant("(v)", (GLib.Variant("b", False),)),
            }[method]

    connection = Connection()

    assert inspect(connection) == (":1.44", "unlocked")
    assert connection.methods == ["GetNameOwner", "Introspect", "ReadAlias", "Get"]


def test_credential_store_probe_main_emits_only_state_and_closes_connection(
    unlock_helper_namespace: dict[str, object],
) -> None:
    namespace = unlock_helper_namespace
    GLib = namespace["GLib"]

    class Connection:
        def __init__(self) -> None:
            self.closed = False

        def call_sync(
            self,
            _destination,
            _path,
            _interface,
            method,
            _parameters,
            _reply_type,
            _flags,
            _timeout,
            _cancellable,
        ):
            return {
                "GetNameOwner": GLib.Variant("(s)", (":1.44",)),
                "Introspect": GLib.Variant("(s)", (UNLOCK_PRIVATE_XML,)),
                "ReadAlias": GLib.Variant(
                    "(o)",
                    ("/org/freedesktop/secrets/collection/login",),
                ),
                "Get": GLib.Variant("(v)", (GLib.Variant("b", False),)),
            }[method]

        def close_sync(self, _cancellable) -> None:
            self.closed = True

    connection = Connection()
    output = io.StringIO()

    returncode = namespace["main"](
        connection_factory=lambda: connection,
        password_reader=lambda: pytest.fail("probe must not read a password"),
        output=output,
        mode="probe",
    )

    assert returncode == 0
    assert output.getvalue() == '{"owner":":1.44","status":"unlocked"}\n'
    assert connection.closed is True


def test_credential_store_probe_maps_missing_owner_without_output(
    unlock_helper_namespace: dict[str, object],
) -> None:
    namespace = unlock_helper_namespace

    class MissingOwnerConnection:
        def __init__(self) -> None:
            self.closed = False

        def call_sync(self, *_args, **_kwargs):
            raise RuntimeError("no owner")

        def close_sync(self, _cancellable) -> None:
            self.closed = True

    connection = MissingOwnerConnection()
    output = io.StringIO()

    returncode = namespace["main"](
        connection_factory=lambda: connection,
        password_reader=lambda: pytest.fail("missing owner must not read a password"),
        output=output,
        mode="probe",
    )

    assert returncode == 22
    assert output.getvalue() == ""
    assert connection.closed is True


def test_unlock_helper_skips_password_when_login_collection_is_already_unlocked(
    launcher: ModuleType,
    unlock_helper_namespace: dict[str, object],
) -> None:
    namespace = unlock_helper_namespace
    unlock = namespace.get("unlock_credential_store")
    assert callable(unlock)
    GLib = namespace["GLib"]

    class AlreadyUnlockedConnection:
        def __init__(self) -> None:
            self.methods: list[str] = []

        def call_sync(
            self,
            _destination,
            _path,
            _interface,
            method,
            _parameters,
            _reply_type,
            _flags,
            _timeout,
            _cancellable,
        ):
            self.methods.append(method)
            replies = {
                "GetNameOwner": GLib.Variant("(s)", (":1.44",)),
                "Introspect": GLib.Variant("(s)", (UNLOCK_PRIVATE_XML,)),
                "ReadAlias": GLib.Variant(
                    "(o)",
                    ("/org/freedesktop/secrets/collection/login",),
                ),
                "Get": GLib.Variant("(v)", (GLib.Variant("b", False),)),
            }
            return replies[method]

    connection = AlreadyUnlockedConnection()

    status = unlock(connection, lambda: pytest.fail("password must not be requested"))

    assert status == "already-unlocked"
    assert connection.methods == ["GetNameOwner", "Introspect", "ReadAlias", "Get"]


def test_unlock_helper_uses_the_existing_daemon_private_method_and_wipes_password(
    launcher: ModuleType,
    unlock_helper_namespace: dict[str, object],
) -> None:
    namespace = unlock_helper_namespace
    unlock = namespace["unlock_credential_store"]
    GLib = namespace["GLib"]

    class LockedConnection:
        def __init__(self) -> None:
            self.methods: list[str] = []
            self.locked = True
            self.secret_seen = b""

        def call_sync(
            self,
            destination,
            _path,
            interface,
            method,
            parameters,
            _reply_type,
            flags,
            _timeout,
            _cancellable,
        ):
            self.methods.append(method)
            assert flags == namespace["NO_AUTO_START"]
            if method == "GetNameOwner":
                return GLib.Variant("(s)", (":1.44",))
            assert destination == ":1.44"
            if method == "Introspect":
                return GLib.Variant("(s)", (UNLOCK_PRIVATE_XML,))
            if method == "ReadAlias":
                return GLib.Variant(
                    "(o)",
                    ("/org/freedesktop/secrets/collection/login",),
                )
            if method == "Get":
                return GLib.Variant("(v)", (GLib.Variant("b", self.locked),))
            if method == "OpenSession":
                return GLib.Variant(
                    "(vo)",
                    (
                        GLib.Variant("s", ""),
                        "/org/freedesktop/secrets/session/s1",
                    ),
                )
            if method == "UnlockWithMasterPassword":
                assert interface == namespace["PRIVATE_INTERFACE"]
                collection, secret = parameters.unpack()
                assert collection == "/org/freedesktop/secrets/collection/login"
                session, parameter, value, content_type = secret
                assert session == "/org/freedesktop/secrets/session/s1"
                assert parameter == []
                assert content_type == "text/plain"
                self.secret_seen = bytes(value)
                self.locked = False
                return GLib.Variant("()", ())
            if method == "Close":
                assert interface == "org.freedesktop.Secret.Session"
                return GLib.Variant("()", ())
            raise AssertionError(f"unexpected method: {method}")

    connection = LockedConnection()
    password = bytearray(b"dummy-login-keyring-password")

    status = unlock(connection, lambda: password)

    assert status == "unlocked"
    assert connection.methods == [
        "GetNameOwner",
        "Introspect",
        "ReadAlias",
        "Get",
        "OpenSession",
        "UnlockWithMasterPassword",
        "Get",
        "Close",
    ]
    assert connection.secret_seen == b"dummy-login-keyring-password"
    assert password == bytearray(len(password))
    assert not ({"Unlock", "CreateCollection", "ChangeLock"} & set(connection.methods))


def test_unlock_helper_fails_closed_when_collection_remains_locked_without_retry(
    launcher: ModuleType,
    unlock_helper_namespace: dict[str, object],
) -> None:
    namespace = unlock_helper_namespace
    unlock = namespace["unlock_credential_store"]
    GLib = namespace["GLib"]

    class StillLockedConnection:
        def __init__(self) -> None:
            self.methods: list[str] = []

        def call_sync(
            self,
            _destination,
            _path,
            _interface,
            method,
            _parameters,
            _reply_type,
            _flags,
            _timeout,
            _cancellable,
        ):
            self.methods.append(method)
            replies = {
                "GetNameOwner": GLib.Variant("(s)", (":1.44",)),
                "Introspect": GLib.Variant("(s)", (UNLOCK_PRIVATE_XML,)),
                "ReadAlias": GLib.Variant(
                    "(o)",
                    ("/org/freedesktop/secrets/collection/login",),
                ),
                "Get": GLib.Variant("(v)", (GLib.Variant("b", True),)),
                "OpenSession": GLib.Variant(
                    "(vo)",
                    (GLib.Variant("s", ""), "/org/freedesktop/secrets/session/s1"),
                ),
                "UnlockWithMasterPassword": GLib.Variant("()", ()),
                "Close": GLib.Variant("()", ()),
            }
            return replies[method]

    connection = StillLockedConnection()
    password = bytearray(b"wrong-password")

    with pytest.raises(namespace["UnlockFailure"]) as caught:
        unlock(connection, lambda: password)

    assert caught.value.returncode == 24
    assert connection.methods.count("UnlockWithMasterPassword") == 1
    assert connection.methods[-2:] == ["Get", "Close"]
    assert password == bytearray(len(password))


def test_unlock_helper_reads_one_hidden_tty_line_and_restores_echo(
    launcher: ModuleType,
    unlock_helper_namespace: dict[str, object],
) -> None:
    namespace = unlock_helper_namespace
    read_password = namespace.get("read_password")
    assert callable(read_password)

    master, slave = pty.openpty()
    original = termios.tcgetattr(slave)
    observed = bytearray()
    expected = b"dummy-login-keyring-password"

    def enter_password() -> None:
        ready, _, _ = select.select([master], [], [], 2)
        assert ready
        observed.extend(os.read(master, 4096))
        os.write(master, expected + b"\n")

    worker = threading.Thread(target=enter_password)
    worker.start()
    restored = None
    try:
        password = read_password(slave)
        restored = termios.tcgetattr(slave)
        worker.join(timeout=2)
        assert not worker.is_alive()
        ready, _, _ = select.select([master], [], [], 0.1)
        if ready:
            observed.extend(os.read(master, 4096))
    finally:
        os.close(master)
        os.close(slave)

    assert password == bytearray(expected)
    assert expected not in observed
    assert b"Login keyring" in observed
    assert restored == original


def test_unlock_helper_discards_queued_input_after_overlength_password(
    launcher: ModuleType,
    unlock_helper_namespace: dict[str, object],
) -> None:
    namespace = unlock_helper_namespace
    read_password = namespace.get("read_password")
    assert callable(read_password)

    master, slave = pty.openpty()
    original = termios.tcgetattr(slave)
    overlength = b"x" * 1025 + b"\n"

    def enter_password() -> None:
        ready, _, _ = select.select([master], [], [], 2)
        assert ready
        os.read(master, 4096)
        os.write(master, overlength)

    worker = threading.Thread(target=enter_password)
    worker.start()
    queued = None
    restored = None
    try:
        with pytest.raises(namespace["UnlockFailure"]) as caught:
            read_password(slave)
        assert caught.value.returncode == 21
        worker.join(timeout=2)
        assert not worker.is_alive()
        restored = termios.tcgetattr(slave)
        os.set_blocking(slave, False)
        try:
            queued = os.read(slave, 4096)
        except BlockingIOError:
            queued = b""
    finally:
        termios.tcsetattr(slave, termios.TCSANOW, original)
        os.close(master)
        os.close(slave)

    assert restored == original
    assert queued == b""


def test_unlock_helper_rejects_missing_private_contract_before_reading_password(
    launcher: ModuleType,
    unlock_helper_namespace: dict[str, object],
) -> None:
    namespace = unlock_helper_namespace
    unlock = namespace["unlock_credential_store"]
    GLib = namespace["GLib"]

    class UnsupportedConnection:
        def __init__(self) -> None:
            self.methods: list[str] = []

        def call_sync(
            self,
            _destination,
            _path,
            _interface,
            method,
            _parameters,
            _reply_type,
            _flags,
            _timeout,
            _cancellable,
        ):
            self.methods.append(method)
            replies = {
                "GetNameOwner": GLib.Variant("(s)", (":1.44",)),
                "Introspect": GLib.Variant("(s)", ("<node/>",)),
                "ReadAlias": GLib.Variant(
                    "(o)",
                    ("/org/freedesktop/secrets/collection/login",),
                ),
                "Get": GLib.Variant("(v)", (GLib.Variant("b", True),)),
            }
            return replies[method]

    connection = UnsupportedConnection()
    with pytest.raises(namespace["UnlockFailure"]) as caught:
        unlock(connection, lambda: pytest.fail("unsupported API must not request a password"))

    assert caught.value.returncode == 23
    assert connection.methods == ["GetNameOwner", "Introspect"]


def test_unlock_helper_main_emits_only_fixed_json_and_closes_its_connection(
    launcher: ModuleType,
    unlock_helper_namespace: dict[str, object],
) -> None:
    namespace = unlock_helper_namespace
    GLib = namespace["GLib"]

    class Connection:
        def __init__(self) -> None:
            self.closed = False

        def call_sync(
            self,
            _destination,
            _path,
            _interface,
            method,
            _parameters,
            _reply_type,
            _flags,
            _timeout,
            _cancellable,
        ):
            replies = {
                "GetNameOwner": GLib.Variant("(s)", (":1.44",)),
                "Introspect": GLib.Variant("(s)", (UNLOCK_PRIVATE_XML,)),
                "ReadAlias": GLib.Variant(
                    "(o)",
                    ("/org/freedesktop/secrets/collection/login",),
                ),
                "Get": GLib.Variant("(v)", (GLib.Variant("b", False),)),
            }
            return replies[method]

        def close_sync(self, _cancellable) -> None:
            self.closed = True

    connection = Connection()
    output = io.StringIO()

    returncode = namespace["main"](
        connection_factory=lambda: connection,
        password_reader=lambda: pytest.fail("already unlocked must not read password"),
        output=output,
    )

    assert returncode == 0
    assert output.getvalue() == '{"status":"already-unlocked"}\n'
    assert connection.closed is True


@pytest.mark.parametrize(
    ("helper_returncode", "expected_code", "expected_action"),
    [
        (20, "KEYRING_RUNTIME_UNAVAILABLE", "install keyring and SecretStorage for /usr/bin/python3"),
        (21, "INTERACTIVE_TTY_REQUIRED", "run jhw-control-host unlock from an interactive terminal"),
        (22, "OS_CREDENTIAL_STORE_UNAVAILABLE", None),
        (23, "OS_CREDENTIAL_STORE_UNLOCK_UNSUPPORTED", None),
        (24, "OS_CREDENTIAL_STORE_UNLOCK_FAILED", None),
        (25, "COMMAND_ABORTED", None),
        (26, "OS_CREDENTIAL_STORE_UNLOCK_FAILED", None),
    ],
)
def test_unlock_maps_helper_failures_without_exposing_helper_output(
    launcher: ModuleType,
    tmp_path: Path,
    helper_returncode: int,
    expected_code: str,
    expected_action: str | None,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.unlock_result = launcher.CommandResult(
        helper_returncode,
        b"password-canary-from-helper",
        b"private-diagnostic-from-helper",
    )

    result = launcher.run_program(
        ["unlock"],
        home=tmp_path,
        environment={},
        uid=os.getuid(),
        command_runner=runner,
        tools=runner.tools,
    )

    expected_error: dict[str, str] = {"code": expected_code}
    if expected_action is not None:
        expected_error["action"] = expected_action
    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": expected_error}
    assert b"password-canary" not in result.stdout + result.stderr
    assert b"private-diagnostic" not in result.stdout + result.stderr


def test_unlock_maps_parent_keyboard_interrupt_without_a_traceback(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.unlock_result = KeyboardInterrupt()

    try:
        result = launcher.run_program(
            ["unlock"],
            home=tmp_path,
            environment={},
            uid=os.getuid(),
            command_runner=runner,
            tools=runner.tools,
        )
    except KeyboardInterrupt:
        result = None

    assert result == launcher.ProgramResult(
        78,
        b"",
        b'{"error":{"code":"COMMAND_ABORTED"}}\n',
    )


def test_preflight_maps_parent_keyboard_interrupt_without_a_traceback(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.control_results[("preflight",)] = KeyboardInterrupt()

    try:
        result = run_secure(launcher, tmp_path, ["preflight"], runner)
    except KeyboardInterrupt:
        result = None

    assert result == launcher.ProgramResult(
        78,
        b"",
        b'{"error":{"code":"COMMAND_ABORTED"}}\n',
    )


@pytest.mark.parametrize(
    "helper_output",
    [
        b"not-json",
        b'{"status":"unlocked","status":"already-unlocked"}',
        b'{"status":"unlocked","extra":true}',
        b'{"status":"unknown"}',
    ],
)
def test_unlock_replaces_malformed_success_with_one_fixed_error(
    launcher: ModuleType,
    tmp_path: Path,
    helper_output: bytes,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.unlock_result = launcher.CommandResult(0, helper_output, b"")

    result = launcher.run_program(
        ["unlock"],
        home=tmp_path,
        environment={},
        uid=os.getuid(),
        command_runner=runner,
        tools=runner.tools,
    )

    assert result.returncode == 78
    assert json.loads(result.stderr) == {
        "error": {"code": "OS_CREDENTIAL_STORE_UNLOCK_FAILED"}
    }


def test_credential_store_probe_locked_stops_before_providers(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.probe_results[0] = launcher.CommandResult(
        0,
        b'{"owner":":1.44","status":"locked"}\n',
        b"",
    )

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {
        "error": {
            "action": "jhw-control-host unlock",
            "code": "OS_CREDENTIAL_STORE_LOCKED",
        }
    }
    assert len(runner.calls) == 1
    assert runner.calls[0]["argv"] == (
        runner.tools.python,
        "-I",
        "-c",
        launcher.UNLOCK_HELPER,
        "probe",
    )
    assert runner.calls[0]["tty_input"] is False


def test_secret_service_owner_change_discards_credentials_before_control(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.probe_results[1] = launcher.CommandResult(
        0,
        b'{"owner":":1.99","status":"unlocked"}\n',
        b"",
    )

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {
        "error": {
            "action": (
                "restore one user Secret Service session and rerun "
                "jhw-control-host preflight"
            ),
            "code": "OS_CREDENTIAL_STORE_CHANGED",
        }
    }
    assert not any(
        call["argv"][:2] == (runner.tools.node, runner.tools.control)
        for call in runner.calls
    )
    assert PROJECT_TOKEN.encode() not in result.stdout + result.stderr
    assert REPOSITORY_TOKEN.encode() not in result.stdout + result.stderr
    assert NOTION_TOKEN.encode() not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [
        (b'{"owner":":1.44","owner":":1.45","status":"unlocked"}', b""),
        (b'{"owner":":1.44","status":"unlocked","extra":true}', b""),
        (b'{"owner":"org.freedesktop.secrets","status":"unlocked"}', b""),
        (b'{"owner":":1.44","status":"unknown"}', b""),
        (
            b'{"owner":":1.44","status":"unlocked"}',
            b"probe-private-diagnostic",
        ),
    ],
)
def test_credential_store_probe_output_failures_are_suppressed(
    launcher: ModuleType,
    tmp_path: Path,
    stdout: bytes,
    stderr: bytes,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.probe_results[0] = launcher.CommandResult(0, stdout, stderr)

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {
        "error": {"code": "OS_CREDENTIAL_STORE_UNAVAILABLE"}
    }
    assert b"probe-private-diagnostic" not in result.stdout + result.stderr
    assert len(runner.calls) == 1


@pytest.mark.parametrize(
    ("helper_returncode", "expected_error"),
    [
        (
            20,
            {
                "action": "install keyring and SecretStorage for /usr/bin/python3",
                "code": "KEYRING_RUNTIME_UNAVAILABLE",
            },
        ),
        (22, {"code": "OS_CREDENTIAL_STORE_UNAVAILABLE"}),
        (23, {"code": "OS_CREDENTIAL_STORE_UNLOCK_UNSUPPORTED"}),
        (26, {"code": "OS_CREDENTIAL_STORE_UNAVAILABLE"}),
    ],
)
def test_credential_store_probe_maps_helper_failures_without_output(
    launcher: ModuleType,
    tmp_path: Path,
    helper_returncode: int,
    expected_error: dict[str, str],
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.probe_results[0] = launcher.CommandResult(
        helper_returncode,
        b"probe-output-canary",
        b"probe-error-canary",
    )

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": expected_error}
    assert b"probe-output-canary" not in result.stdout + result.stderr
    assert b"probe-error-canary" not in result.stdout + result.stderr
    assert len(runner.calls) == 1


def test_validated_session_bus_accepts_only_a_private_uid_owned_unix_socket(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    validator = getattr(launcher, "_validated_session_bus", None)
    assert callable(validator)
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    bus = runtime / "bus"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(bus))
    try:
        assert validator(runtime, uid=os.getuid()) == bus
    finally:
        server.close()


@pytest.mark.parametrize("unsafe_kind", ["runtime-mode", "runtime-symlink", "bus-file", "bus-symlink"])
def test_validated_session_bus_rejects_unsafe_endpoints(
    launcher: ModuleType,
    tmp_path: Path,
    unsafe_kind: str,
) -> None:
    validator = getattr(launcher, "_validated_session_bus", None)
    assert callable(validator)
    real_runtime = tmp_path / "real-runtime"
    real_runtime.mkdir(mode=0o700)
    runtime = real_runtime
    server = None
    if unsafe_kind == "runtime-mode":
        real_runtime.chmod(0o750)
        (real_runtime / "bus").touch()
    elif unsafe_kind == "runtime-symlink":
        runtime = tmp_path / "runtime-link"
        runtime.symlink_to(real_runtime, target_is_directory=True)
        (real_runtime / "bus").touch()
    elif unsafe_kind == "bus-file":
        (real_runtime / "bus").touch()
    else:
        target = real_runtime / "real-bus"
        server = socket.socket(socket.AF_UNIX)
        server.bind(str(target))
        (real_runtime / "bus").symlink_to(target)

    try:
        with pytest.raises(launcher.LauncherError) as caught:
            validator(runtime, uid=os.getuid())
    finally:
        if server is not None:
            server.close()

    assert caught.value.code == "OS_CREDENTIAL_STORE_UNAVAILABLE"


@pytest.mark.parametrize("wrong_owner_target", ["runtime", "bus"])
def test_validated_session_bus_rejects_wrong_endpoint_owner(
    launcher: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wrong_owner_target: str,
) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    bus = runtime / "bus"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(bus))
    target = runtime if wrong_owner_target == "runtime" else bus
    real_lstat = Path.lstat

    def lstat_with_wrong_owner(path: Path):
        metadata = real_lstat(path)
        if path != target:
            return metadata
        fields = list(metadata)
        fields[4] = os.getuid() + 1
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "lstat", lstat_with_wrong_owner)
    try:
        with pytest.raises(launcher.LauncherError) as caught:
            launcher._validated_session_bus(runtime, uid=os.getuid())
    finally:
        server.close()

    assert caught.value.code == "OS_CREDENTIAL_STORE_UNAVAILABLE"


@pytest.mark.parametrize("acl_target", ["runtime", "bus"])
def test_validated_session_bus_rejects_extended_endpoint_acl(
    launcher: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    acl_target: str,
) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    bus = runtime / "bus"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(bus))
    target = runtime if acl_target == "runtime" else bus

    def has_target_acl(path: Path, *, directory: bool) -> bool:
        assert directory is (path == runtime)
        return path == target

    monkeypatch.setattr(launcher, "_has_extended_posix_acl", has_target_acl)
    try:
        with pytest.raises(launcher.LauncherError) as caught:
            launcher._validated_session_bus(runtime, uid=os.getuid())
    finally:
        server.close()

    assert caught.value.code == "OS_CREDENTIAL_STORE_UNAVAILABLE"


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["task", "start"], True),
        (["task", "child-start"], True),
        (["task", "contract"], True),
        (["task", "completion-ready"], True),
        (["task", "promote"], True),
        (["task", "finish"], True),
        (["task", "recover", "--task", TASK_ID, "--expect", CLAIM_ID, "--action", "force-end"], True),
        (["task", "recover", "--task", TASK_ID, "--expect", CLAIM_ID, "--action", "takeover"], True),
        (["task", "recover", "--task", TASK_ID, "--expect", CLAIM_ID, "--action", "cleanup"], True),
        (["task", "status", "--task", TASK_ID], False),
        (["task", "handoff", "--task", TASK_ID], False),
        (["task", "assert-owner", "--task", TASK_ID, "--claim", CLAIM_ID], False),
        (["task", "recover", "--task", TASK_ID, "--expect", CLAIM_ID, "--action", "status"], False),
        (["task", "recover", "--task", TASK_ID, "--expect", CLAIM_ID], True),
        (["task", "recover", "--action", "status", "--action", "status"], True),
        (["task", "recover", "--action", "unknown"], True),
    ],
)
def test_task_hidden_preflight_classification(
    launcher: ModuleType,
    argv: list[str],
    expected: bool,
) -> None:
    assert launcher._task_requires_preflight(argv) is expected


def test_interactive_runner_restores_terminal_state_after_timeout(
    launcher: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    master, slave = pty.openpty()
    original = termios.tcgetattr(slave)
    real_open = open

    def controlled_open(path, mode="r", buffering=-1, *args, **kwargs):
        if path == "/dev/tty":
            return os.fdopen(os.dup(slave), mode, buffering=buffering)
        return real_open(path, mode, buffering, *args, **kwargs)

    monkeypatch.setattr("builtins.open", controlled_open)
    child = (
        "import os,termios,time; "
        "state=termios.tcgetattr(0); state[3]&=~termios.ECHO; "
        "termios.tcsetattr(0,termios.TCSANOW,state); "
        "os.write(0,b'ready'); time.sleep(30)"
    )
    timeout_input = b"timeout-password-canary\n"

    def enter_password() -> None:
        ready, _, _ = select.select([master], [], [], 2)
        assert ready
        assert b"ready" in os.read(master, 4096)
        os.write(master, timeout_input)

    worker = threading.Thread(target=enter_password)
    worker.start()
    restored = None
    queued = None
    try:
        with pytest.raises(launcher.CommandTimeout):
            launcher.run_bounded(
                ["/usr/bin/python3", "-I", "-c", child],
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                timeout_seconds=0.2,
                max_output_bytes=1024,
                tty_input=True,
            )
        worker.join(timeout=2)
        assert not worker.is_alive()
        restored = termios.tcgetattr(slave)
        os.set_blocking(slave, False)
        try:
            queued = os.read(slave, 4096)
        except BlockingIOError:
            queued = b""
    finally:
        termios.tcsetattr(slave, termios.TCSANOW, original)
        os.close(master)
        os.close(slave)

    assert restored == original
    assert queued == b""


@pytest.mark.parametrize(
    ("argv", "expected_control", "expected_stdout"),
    [
        (
            ["preflight"],
            [("preflight",)],
            PREFLIGHT_OUTPUT,
        ),
        (
            ["portfolio", "status", "--project", "prj-claude-config"],
            [("portfolio", "status", "--project", "prj-claude-config")],
            PORTFOLIO_PROJECTED,
        ),
        (
            list(REPOSITORY_REGISTER_REQUEST),
            [("preflight",), REPOSITORY_REGISTER_REQUEST],
            json.dumps(
                {
                    "command": "repository register",
                    "result": REPOSITORY_REGISTER_RESULT,
                },
                separators=(",", ":"),
                sort_keys=True,
            ).encode() + b"\n",
        ),
        (
            list(PROJECT_REGISTER_REQUEST),
            [("preflight",), PROJECT_REGISTER_REQUEST],
            json.dumps(
                {
                    "command": "project register",
                    "result": PROJECT_REGISTER_RESULT,
                },
                separators=(",", ":"),
                sort_keys=True,
            ).encode() + b"\n",
        ),
        (
            ["task", "start", "--issue", "https://example.test/issues/28"],
            [("preflight",), ("task", "start", "--issue", "https://example.test/issues/28")],
            json.dumps(
                {
                    "command": "task start",
                    "result": {
                        "branch": TASK_BRANCH,
                        "claim_id": CLAIM_ID,
                        "task_id": TASK_ID,
                        "worktree_ref": WORKTREE_REF,
                    },
                },
                separators=(",", ":"),
                sort_keys=True,
            ).encode()
            + b"\n",
        ),
    ],
)
def test_allowed_commands_use_stores_and_forward_safe_result_exactly(
    launcher: ModuleType,
    tmp_path: Path,
    argv: list[str],
    expected_control: list[tuple[str, ...]],
    expected_stdout: bytes,
) -> None:
    runner = FakeCommandRunner(launcher)

    result = run_secure(launcher, tmp_path, argv, runner)

    assert result.returncode == 0
    assert result.stderr == b""
    assert json.loads(result.stdout) == json.loads(expected_stdout)
    probe_argv = (
        runner.tools.python,
        "-I",
        "-c",
        launcher.UNLOCK_HELPER,
        "probe",
    )
    assert runner.calls[0]["argv"] == probe_argv
    assert runner.calls[1]["argv"] == (
        runner.tools.python,
        "-I",
        "-c",
        launcher.KEYRING_HELPER,
    )
    assert runner.calls[2]["argv"] == (
        runner.tools.gh,
        "auth",
        "status",
        "--hostname",
        "github.com",
        "--active",
        "--show-token",
        "--json",
        "hosts",
    )
    assert runner.calls[3]["argv"] == probe_argv
    assert [call["argv"][2:] for call in runner.calls[4:]] == expected_control

    provider_envs = [call["env"] for call in runner.calls[:4]]
    for index, env in enumerate(provider_envs):
        assert env["HOME"] == str(tmp_path)
        assert env["PATH"] == launcher.TRUSTED_PATH
        assert env["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path=/run/user/{os.getuid()}/bus"
        if index == 1:
            assert env["PYTHON_KEYRING_BACKEND"] == launcher.SAFE_KEYRING_BACKEND
        else:
            assert "PYTHON_KEYRING_BACKEND" not in env
        for name in (
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "GH_PROJECT_TOKEN",
            "GH_REPO_TOKEN",
            "NOTION_API_KEY",
            "GH_CONFIG_DIR",
            "GH_HOST",
            "PYTHONPATH",
            "PYTHONHOME",
            "NODE_OPTIONS",
            "LD_PRELOAD",
            "BASH_ENV",
            "GIT_ASKPASS",
        ):
            assert name not in env

    for call in runner.calls[4:]:
        env = call["env"]
        assert env["GH_PROJECT_TOKEN"] == PROJECT_TOKEN
        assert env["GH_REPO_TOKEN"] == REPOSITORY_TOKEN
        assert env["NOTION_API_KEY"] == NOTION_TOKEN
        assert env["PATH"] == launcher.TRUSTED_PATH
        assert env["HOME"] == str(tmp_path)
        assert "NODE_OPTIONS" not in env
        assert "PYTHONPATH" not in env
        assert "LD_PRELOAD" not in env


@pytest.mark.parametrize(
    "mutate",
    [
        lambda result: result.update({"repo_id": "repo-other"}),
        lambda result: result.update({"slug": "jhw7500/other"}),
        lambda result: result.update({"allow_public": False}),
        lambda result: result.update({"created": "true"}),
        lambda result: result.update({"repo_path": "/srv/source/meta-cts-wlan"}),
        lambda result: result.pop("created"),
    ],
)
def test_repository_register_rejects_unbound_or_extra_success_fields(
    launcher: ModuleType,
    tmp_path: Path,
    mutate,
) -> None:
    runner = FakeCommandRunner(launcher)
    malformed = dict(REPOSITORY_REGISTER_RESULT)
    mutate(malformed)
    runner.control_results[REPOSITORY_REGISTER_REQUEST] = launcher.CommandResult(
        0,
        json.dumps(
            {"command": "repository register", "result": malformed},
            separators=(",", ":"),
        ).encode() + b"\n",
        b"",
    )

    result = run_secure(
        launcher,
        tmp_path,
        list(REPOSITORY_REGISTER_REQUEST),
        runner,
    )

    assert result.returncode == 78
    assert not result.stdout
    assert json.loads(result.stderr)["error"]["code"] in {
        "CONTROL_OUTPUT_INVALID",
        "SENSITIVE_OUTPUT_REJECTED",
    }
    assert [call["argv"][2:] for call in runner.calls[4:]] == [
        ("preflight",),
        REPOSITORY_REGISTER_REQUEST,
    ]


@pytest.mark.parametrize("created", [True, False])
def test_repository_register_short_checkout_path_does_not_collide_with_slug(
    launcher: ModuleType,
    tmp_path: Path,
    created: bool,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = (
        "repository", "register",
        "--repo-id", "repo-meta",
        "--slug", "owner/meta",
        "--repo-path", "/m",
        "--allow-public", "true",
    )
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(
            {
                "command": "repository register",
                "result": {
                    "repo_id": "repo-meta",
                    "slug": "owner/meta",
                    "allow_public": True,
                    "created": created,
                },
            },
            separators=(",", ":"),
        ).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 0
    assert json.loads(result.stdout)["result"]["created"] is created
    assert result.stderr == b""


def test_repository_register_still_rejects_exact_checkout_path_in_result(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = (
        "repository", "register",
        "--repo-id", "repo-meta",
        "--slug", "owner/meta",
        "--repo-path", "/m",
        "--allow-public", "true",
    )
    payload = {
        "command": "repository register",
        "result": {
            "repo_id": "repo-meta",
            "slug": "owner/meta",
            "allow_public": True,
            "created": True,
            "detail": "registration leaked /m after mutation",
        },
    }
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(payload, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(
        launcher,
        tmp_path,
        list(command),
        runner,
    )

    assert result.returncode == 78
    assert json.loads(result.stderr) == {
        "error": {"code": "SENSITIVE_OUTPUT_REJECTED"},
    }


@pytest.mark.parametrize("canary_source", ["credential", "config"])
def test_repository_register_bound_slug_does_not_hide_strict_canary(
    launcher: ModuleType,
    canary_source: str,
) -> None:
    command = (
        "repository", "register",
        "--repo-id", "repo-meta",
        "--slug", "owner/meta",
        "--repo-path", "/m",
        "--allow-public", "true",
    )
    result = launcher.CommandResult(
        0,
        json.dumps(
            {
                "command": "repository register",
                "result": {
                    "repo_id": "repo-meta",
                    "slug": "owner/meta",
                    "allow_public": True,
                    "created": True,
                },
            },
            separators=(",", ":"),
        ).encode() + b"\n",
        b"",
    )

    projected = launcher._program_result(
        result,
        command=command,
        credentials=launcher.Credentials(
            project=("owner/meta" if canary_source == "credential" else "project-token"),
            repository="repository-token",
            notion="notion-token",
        ),
        protected_paths=(("owner/meta",) if canary_source == "config" else ("/config",)),
        build_host="build-host",
        trusted_checkout_path="/m",
    )

    assert projected.returncode == 78
    assert json.loads(projected.stderr) == {
        "error": {"code": "SENSITIVE_OUTPUT_REJECTED"},
    }


@pytest.mark.parametrize(
    "mutate",
    [
        lambda result: result.update({"project_id": "prj-other"}),
        lambda result: result.update({"project_item_id": ""}),
        lambda result: result.update({"source_node_id": "node\nrecord"}),
        lambda result: result.update({"project_item_id": "/private/path"}),
        lambda result: result.update({"project_item_id": "A" * 257}),
        lambda result: result.update({"source_node_id": "가" * 43}),
        lambda result: result.update({"created": True}),
        lambda result: result.pop("source_node_id"),
    ],
    ids=[
        "project-mismatch", "empty-item-id", "unsafe-node-id", "path-like-item-id",
        "item-id-over-256-bytes", "node-id-over-128-bytes", "extra-field", "missing-field",
    ],
)
def test_project_register_rejects_unbound_or_nonpublic_success_fields(
    launcher: ModuleType,
    tmp_path: Path,
    mutate,
) -> None:
    runner = FakeCommandRunner(launcher)
    malformed = dict(PROJECT_REGISTER_RESULT)
    mutate(malformed)
    runner.control_results[PROJECT_REGISTER_REQUEST] = launcher.CommandResult(
        0,
        json.dumps(
            {"command": "project register", "result": malformed},
            separators=(",", ":"),
        ).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(PROJECT_REGISTER_REQUEST), runner)

    assert result.returncode == 78
    assert not result.stdout
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}
    assert [call["argv"][2:] for call in runner.calls[4:]] == [
        ("preflight",),
        PROJECT_REGISTER_REQUEST,
    ]


@pytest.mark.parametrize("surface", ["success-stdout", "error-stderr"])
@pytest.mark.parametrize("canary_source", ["credential", "protected-path"])
def test_project_register_rejects_sensitive_child_output_on_both_streams(
    launcher: ModuleType,
    tmp_path: Path,
    surface: str,
    canary_source: str,
) -> None:
    runner = FakeCommandRunner(launcher)
    canary = (
        PROJECT_TOKEN
        if canary_source == "credential"
        else str(tmp_path / ".config" / "jhw-control" / "control.env")
    )
    if surface == "success-stdout":
        unsafe = dict(PROJECT_REGISTER_RESULT, project_item_id=canary)
        child_result = launcher.CommandResult(
            0,
            json.dumps(
                {"command": "project register", "result": unsafe},
                separators=(",", ":"),
            ).encode() + b"\n",
            b"",
        )
    else:
        child_result = launcher.CommandResult(
            1,
            b"",
            json.dumps(
                {
                    "error": {
                        "code": "COMMAND_FAILED",
                        "detail": {"command": canary, "exit_code": 1},
                    }
                },
                separators=(",", ":"),
            ).encode() + b"\n",
        )
    runner.control_results[PROJECT_REGISTER_REQUEST] = child_result

    result = run_secure(launcher, tmp_path, list(PROJECT_REGISTER_REQUEST), runner)

    assert result.returncode == 78
    assert not result.stdout
    assert json.loads(result.stderr) == {"error": {"code": "SENSITIVE_OUTPUT_REJECTED"}}
    assert canary.encode() not in result.stderr


@pytest.mark.parametrize("argv", [
    list(REPOSITORY_REGISTER_REQUEST),
    list(PROJECT_REGISTER_REQUEST),
    ["task", "start"],
    ["task", "child-start"],
    ["task", "contract"],
    ["task", "completion-ready"],
    ["task", "promote"],
    ["task", "finish"],
    ["task", "recover", "--action", "cleanup"],
])
def test_v4_mutations_stop_after_failed_hidden_preflight(
    launcher: ModuleType,
    tmp_path: Path,
    argv: list[str],
) -> None:
    runner = FakeCommandRunner(launcher)
    failure = launcher.CommandResult(
        78, b"", b'{"error":{"code":"PREFLIGHT_UNAVAILABLE"}}\n',
    )
    runner.control_results[("preflight",)] = failure

    result = run_secure(launcher, tmp_path, argv, runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "PREFLIGHT_UNAVAILABLE"}}
    assert [call["argv"][2:] for call in runner.calls[4:]] == [("preflight",)]


@pytest.mark.parametrize("argv", [
    ["task", "status", "--task", TASK_ID],
    ["task", "handoff", "--task", TASK_ID],
    ["task", "assert-owner", "--task", TASK_ID, "--claim", CLAIM_ID],
    ["task", "recover", "--task", TASK_ID, "--expect", CLAIM_ID, "--action", "status"],
])
def test_v4_read_only_commands_skip_hidden_preflight(
    launcher: ModuleType,
    tmp_path: Path,
    argv: list[str],
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.control_results[tuple(argv)] = launcher.CommandResult(
        1, b"", b'{"error":{"code":"SAFE_READ_FAILURE"}}\n',
    )

    run_secure(launcher, tmp_path, argv, runner)

    assert [call["argv"][2:] for call in runner.calls[4:]] == [tuple(argv)]


@pytest.mark.parametrize("title", ["한" * 100, "😀" * 128])
def test_portfolio_accepts_upstream_valid_unicode_title_lengths(
    launcher: ModuleType,
    tmp_path: Path,
    title: str,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("portfolio", "status")
    payload = {
        "command": "portfolio status",
        "result": {
            "page_id": "page-1",
            "markdown": "ready",
            "items": [
                {
                    "project_item_id": "PVTI_fixture",
                    "source_node_id": "I_fixture",
                    "project_id": "prj-claude-config",
                    "title": title,
                    "objective": "한" * 2000,
                    "repo_ids": ["repo-claude-config"],
                    "fields": {
                        "status": "active",
                        "priority": "P1",
                        "health": "on-track",
                        "next_action": f"task:{TASK_ID}",
                        "last_reviewed": "2026-08-26",
                    },
                    "stale": False,
                }
            ],
            "repositories": [],
            "truncated": False,
            "total_items": 1,
        },
    }
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 0
    assert json.loads(result.stdout)["result"]["items"][0]["title"] == title


@pytest.mark.parametrize("title", ["x" * 257, "😀" * 129])
def test_portfolio_rejects_titles_over_upstream_utf16_limit(
    launcher: ModuleType,
    tmp_path: Path,
    title: str,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("portfolio", "status")
    payload = {
        "command": "portfolio status",
        "result": {
            "page_id": "page-1",
            "markdown": "ready",
            "items": [
                {
                    "project_item_id": "PVTI_fixture",
                    "source_node_id": "I_fixture",
                    "project_id": "prj-claude-config",
                    "title": title,
                    "objective": "objective",
                    "repo_ids": ["repo-claude-config"],
                    "fields": {
                        "status": "active",
                        "priority": "P1",
                        "health": "on-track",
                        "next_action": f"task:{TASK_ID}",
                        "last_reviewed": "2026-08-26",
                    },
                    "stale": False,
                }
            ],
            "repositories": [],
            "truncated": False,
            "total_items": 1,
        },
    }
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize(
    ("field", "value", "expected_returncode"),
    [
        ("project_item_id", "A" * 256, 0),
        ("project_item_id", "A" * 257, 78),
        ("source_node_id", "N" * 128, 0),
        ("source_node_id", "N" * 129, 78),
    ],
)
def test_portfolio_github_ids_match_upstream_byte_bounds(
    launcher: ModuleType,
    tmp_path: Path,
    field: str,
    value: str,
    expected_returncode: int,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("portfolio", "status")
    payload = portfolio_contract_payload(**{field: value})
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(payload, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == expected_returncode
    if expected_returncode:
        assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize(
    ("slug", "expected_returncode"),
    [
        (f"{'a' * 39}/{'r' * 100}", 0),
        ("bad_owner/repo", 78),
        (f"{'a' * 40}/repo", 78),
        (f"owner/{'r' * 101}", 78),
    ],
)
def test_portfolio_repository_slug_matches_upstream_schema(
    launcher: ModuleType,
    tmp_path: Path,
    slug: str,
    expected_returncode: int,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("portfolio", "status")
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(
            portfolio_contract_payload(slug=slug),
            separators=(",", ":"),
        ).encode()
        + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == expected_returncode
    if expected_returncode:
        assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


def test_keyring_backend_selection_ignores_ambient_configuration(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    environment = {
        "PYTHON_KEYRING_BACKEND": "evil_backend.Keyring",
        "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}",
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{os.getuid()}/bus",
    }

    selected = launcher._keyring_environment(tmp_path, environment, uid=os.getuid())

    assert selected["PYTHON_KEYRING_BACKEND"] == launcher.SAFE_KEYRING_BACKEND
    assert "type(backend) is not SecretServiceKeyring" in launcher.KEYRING_HELPER
    assert "backend.get_password" in launcher.KEYRING_HELPER
    assert "keyring.get_password" not in launcher.KEYRING_HELPER


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload.update({"command": "task finish"}),
        lambda payload: payload["result"]["claim"].update({"task_id": TASK_ID[:-1] + "c"}),
        lambda payload: payload["result"].update({"branch": "task/different"}),
        lambda payload: payload["result"].update({"worktree_ref": "/tmp/untrusted"}),
        lambda payload: payload["result"]["claim"].update({"host": "other-build-host"}),
        lambda payload: (
            payload["result"].update(
                {"branch": "task/ffffffffffff-other", "worktree_ref": "wt-ffffffffffff-other"}
            ),
            payload["result"]["claim"].update(
                {"branch": "task/ffffffffffff-other", "worktree_ref": "wt-ffffffffffff-other"}
            ),
        ),
    ],
)
def test_task_start_output_requires_exact_consistent_source_shape(
    launcher: ModuleType,
    tmp_path: Path,
    mutate,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "start", "--issue", "https://example.test/issues/28")
    payload = json.loads(runner.control_results[command].stdout)
    mutate(payload)
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(payload, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize(
    "downstream_only",
    [
        {"kind": "future-kind", "task_role": "future-role"},
        {"kind": None, "task_role": {"future": True}},
        {"future_task_field": ["safe", "json"]},
    ],
)
def test_task_start_ignores_downstream_only_task_fields(
    launcher: ModuleType,
    tmp_path: Path,
    downstream_only: dict[str, object],
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "start", "--issue", "https://example.test/issues/28")
    payload = json.loads(runner.control_results[command].stdout)
    payload["result"]["task"].update(downstream_only)
    payload["result"]["reused"] = {"future": "shape"}
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(payload, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 0
    assert set(json.loads(result.stdout)["result"]) == {
        "task_id", "claim_id", "branch", "worktree_ref",
    }


def test_task_start_output_projects_only_approved_fields(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "start", "--issue", "https://example.test/issues/28")
    payload = json.loads(runner.control_results[command].stdout)
    payload["journal_warning"] = {"code": "JOURNAL_WRITE_FAILED"}
    payload["result"]["future_safe"] = {"ignored": True}
    payload["result"]["task"]["future_safe"] = {"ignored": True}
    payload["result"]["claim"]["future_safe"] = {"ignored": True}
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(payload, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert json.loads(result.stdout) == {
        "command": "task start",
        "journal_warning": {"code": "JOURNAL_WRITE_FAILED"},
        "result": {
            "branch": TASK_BRANCH,
            "claim_id": CLAIM_ID,
            "task_id": TASK_ID,
            "worktree_ref": WORKTREE_REF,
        },
    }


def test_task_start_success_is_bound_to_an_explicit_task_request(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    source_command = ("task", "start", "--issue", "https://example.test/issues/28")
    command = ("task", "start", "--task", TASK_ID)
    runner.control_results[command] = runner.control_results[source_command]

    accepted = run_secure(launcher, tmp_path, list(command), runner)

    assert accepted.returncode == 0
    payload = json.loads(runner.control_results[source_command].stdout)
    payload["result"]["task"]["task_id"] = OTHER_TASK_ID
    payload["result"]["claim"].update(
        {
            "task_id": OTHER_TASK_ID,
            "branch": OTHER_TASK_BRANCH,
            "worktree_ref": OTHER_WORKTREE_REF,
        }
    )
    payload["result"].update(
        {"branch": OTHER_TASK_BRANCH, "worktree_ref": OTHER_WORKTREE_REF}
    )
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(payload, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    rejected = run_secure(launcher, tmp_path, list(command), runner)

    assert rejected.returncode == 78
    assert json.loads(rejected.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize(
    "command",
    [
        (
            "task",
            "start",
            "--project",
            "prj-another-project",
            "--repo-id",
            "repo-claude-config",
        ),
        (
            "task",
            "start",
            "--project",
            "prj-claude-config",
            "--repo-id",
            "repo-another-repository",
        ),
    ],
)
def test_task_registration_success_is_bound_to_explicit_project_and_repository(
    launcher: ModuleType,
    tmp_path: Path,
    command: tuple[str, ...],
) -> None:
    runner = FakeCommandRunner(launcher)
    source_command = ("task", "start", "--issue", "https://example.test/issues/28")
    runner.control_results[command] = runner.control_results[source_command]

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize("leaks_path", [False, True])
def test_task_start_latest_handoff_is_strict_and_path_scanned(
    launcher: ModuleType,
    tmp_path: Path,
    leaks_path: bool,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "start", "--issue", "https://example.test/issues/28")
    payload = json.loads(runner.control_results[command].stdout)
    sections = {
        "Progress Since Last Checkpoint": "implemented",
        "Git State": "clean",
        "Validation Performed": "tests pass",
        "Failures and Uncertainty": "none",
        "Session-Local Next Step": "continue",
        "Related ADR and Evidence": "design doc",
    }
    if leaks_path:
        sections["Git State"] = str(tmp_path / ".config" / "jhw-control" / "control.env")
    payload["result"]["latest_handoff"] = {
        "handoff_pointer": f"handoffs/{TASK_ID}/{CLAIM_ID}.md",
        "claim_id": CLAIM_ID,
        "generated_at": "2026-08-26T00:01:00.000Z",
        "sections": sections,
        "truncated": False,
    }
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(payload, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    if leaks_path:
        assert result.returncode == 78
        assert json.loads(result.stderr) == {"error": {"code": "SENSITIVE_OUTPUT_REJECTED"}}
    else:
        assert result.returncode == 0
        assert json.loads(result.stdout)["result"]["latest_handoff"]["sections"] == sections


def test_task_start_success_never_echoes_source_repo_path(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    source_command = ("task", "start", "--issue", "https://example.test/issues/28")
    source_result = runner.control_results[source_command]
    repo_path = tmp_path / "source-checkout"
    command = ("task", "start", "--repo-path", str(repo_path), "--session", "codex-test")
    runner.control_results[command] = source_result

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 0
    assert str(repo_path).encode() not in result.stdout + result.stderr
    assert json.loads(result.stdout)["result"]["worktree_ref"] == WORKTREE_REF


def test_control_output_requires_json_stream_contract(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.control_results[("preflight",)] = launcher.CommandResult(75, b"safe stdout\n", b"safe stderr\n")

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize(("command", "upstream_result"), GENERIC_TASK_SUCCESSES)
def test_v4_generic_task_results_are_canonicalized_without_schema_duplication(
    launcher: ModuleType,
    tmp_path: Path,
    command: tuple[str, ...],
    upstream_result: dict[str, object],
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.control_results[command] = task_success(launcher, command, upstream_result)

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 0
    assert json.loads(result.stdout) == {
        "command": " ".join(command[:2]),
        "result": upstream_result,
    }


def test_task_child_start_projects_only_four_coordinates(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    command = ("task", "child-start", "--parent", OTHER_TASK_ID)
    runner = FakeCommandRunner(launcher)
    raw_start = json.loads(
        runner.control_results[("task", "start", "--issue", "https://example.test/issues/28")].stdout
    )
    raw_start["command"] = "task child-start"
    raw_start["result"]["future_safe"] = {"ignored": True}
    runner.control_results[command] = launcher.CommandResult(
        0, json.dumps(raw_start, separators=(",", ":")).encode() + b"\n", b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert json.loads(result.stdout) == {
        "command": "task child-start",
        "result": {
            "task_id": TASK_ID,
            "claim_id": CLAIM_ID,
            "branch": TASK_BRANCH,
            "worktree_ref": WORKTREE_REF,
        },
    }


@pytest.mark.parametrize("upstream_result", [None, [], "text", 1, True])
def test_v4_generic_task_success_requires_a_result_object(
    launcher: ModuleType,
    tmp_path: Path,
    upstream_result: object,
) -> None:
    command = ("task", "status", "--task", TASK_ID)
    runner = FakeCommandRunner(launcher)
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps({"command": "task status", "result": upstream_result}).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
def test_v4_generic_task_result_rejects_non_json_numeric_constants(
    launcher: ModuleType,
    tmp_path: Path,
    constant: bytes,
) -> None:
    command = ("task", "status", "--task", TASK_ID)
    runner = FakeCommandRunner(launcher)
    runner.control_results[command] = launcher.CommandResult(
        0,
        b'{"command":"task status","result":{"value":' + constant + b"}}\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize("value", [b"1e10000", b"-1e10000"])
def test_v4_generic_task_result_rejects_non_finite_exponent_overflow(
    launcher: ModuleType,
    tmp_path: Path,
    value: bytes,
) -> None:
    command = ("task", "status", "--task", TASK_ID)
    runner = FakeCommandRunner(launcher)
    runner.control_results[command] = launcher.CommandResult(
        0,
        b'{"command":"task status","result":{"value":' + value + b"}}\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert not result.stdout
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


def test_task_finish_runs_hidden_preflight_then_forwards_safe_result(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.control_results[FINISH_REQUEST] = launcher.CommandResult(
        0,
        json.dumps({"command": "task finish", "result": FINISH_RESULT}, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(FINISH_REQUEST), runner)

    assert result.returncode == 0
    assert json.loads(result.stdout) == {"command": "task finish", "result": FINISH_RESULT}
    assert [call["argv"][2:] for call in runner.calls[4:]] == [("preflight",), FINISH_REQUEST]


def test_task_finish_hidden_preflight_failure_skips_lifecycle_mutation(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    failure = launcher.CommandResult(78, b"", b'{"error":{"code":"PREFLIGHT_UNAVAILABLE"}}\n')
    runner.control_results[("preflight",)] = failure

    result = run_secure(launcher, tmp_path, list(FINISH_REQUEST), runner)

    assert result == launcher.ProgramResult(failure.returncode, failure.stdout, failure.stderr)
    assert [call["argv"][2:] for call in runner.calls[4:]] == [("preflight",)]


@pytest.mark.parametrize(
    "status_result",
    [
        {**FINISH_RESULT, "status": "completed", "worktree_removed": True, "handoff_pointer": None},
        {**FINISH_RESULT, "status": "abandoned", "worktree_removed": False, "handoff_pointer": None, "cleanup_error": "WORKTREE_CLEANUP_FAILED"},
    ],
)
def test_task_finish_projects_completed_and_abandoned_results(
    launcher: ModuleType,
    tmp_path: Path,
    status_result: dict[str, object],
) -> None:
    runner = FakeCommandRunner(launcher)
    request = (*FINISH_REQUEST[:6], "--status", str(status_result["status"]), "--validation", "pytest: pass")
    result_payload = {key: value for key, value in status_result.items() if value is not None}
    runner.control_results[request] = launcher.CommandResult(
        0,
        json.dumps({"command": "task finish", "result": result_payload}, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(request), runner)

    assert result.returncode == 0
    assert json.loads(result.stdout) == {"command": "task finish", "result": result_payload}


def test_task_finish_projects_only_approved_fields(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    result_payload = {**FINISH_RESULT, "future_safe": {"ignored": True}}
    runner.control_results[FINISH_REQUEST] = launcher.CommandResult(
        0,
        json.dumps({"command": "task finish", "result": result_payload}, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(FINISH_REQUEST), runner)

    assert result.returncode == 0
    assert json.loads(result.stdout) == {"command": "task finish", "result": FINISH_RESULT}


@pytest.mark.parametrize(
    "mutate",
    [
        lambda result: result.update({"task_id": OTHER_TASK_ID}),
        lambda result: result.update({"claim_id": OTHER_CLAIM_ID}),
        lambda result: result.update({"status": "completed"}),
        lambda result: result.update({"released_at": "2026-02-30T00:00:00Z"}),
        lambda result: result.update({"worktree_removed": "false"}),
        lambda result: result.update({"handoff_pointer": f"/handoffs/{TASK_ID}/{CLAIM_ID}.md"}),
        lambda result: result.update({"handoff_pointer": f"handoffs/{OTHER_TASK_ID}/{CLAIM_ID}.md"}),
        lambda result: result.update({"cleanup_error": "anything"}),
        lambda result: result.pop("released_at"),
    ],
)
def test_task_finish_rejects_malformed_success_without_payload(
    launcher: ModuleType,
    tmp_path: Path,
    mutate,
) -> None:
    runner = FakeCommandRunner(launcher)
    malformed = dict(FINISH_RESULT)
    mutate(malformed)
    runner.control_results[FINISH_REQUEST] = launcher.CommandResult(
        0,
        json.dumps({"command": "task finish", "result": malformed}, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(FINISH_REQUEST), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}
    assert not result.stdout


def test_task_finish_success_preserves_outer_warnings(launcher: ModuleType, tmp_path: Path) -> None:
    runner = FakeCommandRunner(launcher)
    payload = {
        "command": "task finish",
        "result": FINISH_RESULT,
        "journal_warning": {"code": "JOURNAL_WRITE_FAILED"},
        "registration_record_warning": {"code": "REGISTRATION_RECORD_UNWRITABLE"},
    }
    runner.control_results[FINISH_REQUEST] = launcher.CommandResult(
        0, json.dumps(payload, separators=(",", ":")).encode() + b"\n", b"",
    )

    result = run_secure(launcher, tmp_path, list(FINISH_REQUEST), runner)

    assert json.loads(result.stdout) == {
        "command": "task finish",
        "journal_warning": {"code": "JOURNAL_WRITE_FAILED"},
        "registration_record_warning": {"code": "REGISTRATION_RECORD_UNWRITABLE"},
        "result": FINISH_RESULT,
    }


@pytest.mark.parametrize(
    "error",
    [
        {"code": "lowercase"},
        {"code": "A"},
        {"code": "_LEADING"},
        {"code": "A" * 65},
        {"code": 7},
        {"code": "SAFE_CODE", "reason": "Uppercase"},
        {"code": "SAFE_CODE", "reason": "has-hyphen"},
        {"code": "SAFE_CODE", "reason": "a" * 65},
    ],
)
def test_error_code_and_reason_formats_are_bounded(
    launcher: ModuleType,
    tmp_path: Path,
    error: dict[str, object],
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "status", "--task", TASK_ID)
    runner.control_results[command] = launcher.CommandResult(
        1, b"", json.dumps({"error": error}).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


def test_safe_reason_survives_and_unrecognized_details_are_dropped(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "status", "--task", TASK_ID)
    runner.control_results[command] = launcher.CommandResult(
        1,
        b"",
        b'{"error":{"code":"FUTURE_STABLE_ERROR","reason":"new_safe_reason","diagnostic":"drop-me","nested":{"drop":true}}}\n',
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert json.loads(result.stderr) == {
        "error": {"code": "FUTURE_STABLE_ERROR", "reason": "new_safe_reason"},
    }


def test_escaped_secret_next_to_lone_surrogate_in_discarded_field_is_rejected(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "status", "--task", TASK_ID)
    payload = {
        "error": {
            "code": "FUTURE_STABLE_ERROR",
            "reason": "safe_reason",
            "diagnostic": f"{chr(0xD800)}{PROJECT_TOKEN}",
        },
    }
    output = json.dumps(payload, separators=(",", ":")).encode()
    escaped_secret = "".join(f"\\u{ord(character):04x}" for character in PROJECT_TOKEN).encode()
    output = output.replace(PROJECT_TOKEN.encode(), escaped_secret) + b"\n"
    assert PROJECT_TOKEN.encode() not in output
    runner.control_results[command] = launcher.CommandResult(1, b"", output)

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "SENSITIVE_OUTPUT_REJECTED"}}
    assert PROJECT_TOKEN.encode() not in result.stdout + result.stderr


def test_bounded_command_failure_detail_survives_secure_projection(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "status", "--task", TASK_ID)
    detail = {
        "command": "git",
        "exit_code": 128,
        "stderr_head": "fatal: cannot change directory\n\u0000",
    }
    runner.control_results[command] = launcher.CommandResult(
        1,
        b"",
        json.dumps({"error": {"code": "COMMAND_FAILED", "detail": detail}}).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert json.loads(result.stderr) == {
        "error": {"code": "COMMAND_FAILED", "detail": detail},
    }
    assert b"\\n" in runner.control_results[command].stderr
    assert b"\\u0000" in runner.control_results[command].stderr


@pytest.mark.parametrize("exit_code", [None, 1, 9_007_199_254_740_991, 1.0])
def test_command_failure_detail_accepts_positive_safe_integer_or_null(
    launcher: ModuleType,
    tmp_path: Path,
    exit_code: int | float | None,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "status", "--task", TASK_ID)
    detail = {"command": "git", "exit_code": exit_code}
    runner.control_results[command] = launcher.CommandResult(
        1,
        b"",
        json.dumps({"error": {"code": "COMMAND_FAILED", "detail": detail}}).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert json.loads(result.stderr) == {
        "error": {"code": "COMMAND_FAILED", "detail": {"command": "git", "exit_code": exit_code}},
    }


@pytest.mark.parametrize(
    "detail",
    [
        {"command": "", "exit_code": 128},
        {"command": "git", "exit_code": True},
        {"command": "git", "exit_code": -1},
        {"command": "git", "exit_code": 9_007_199_254_740_992},
        {"command": "git", "exit_code": 1.5},
        {"command": "git\nstatus", "exit_code": 128},
        {"command": "한" * 86, "exit_code": 128},
        {"command": chr(0xD800), "exit_code": 128},
        {"exit_code": 128},
        {"command": "git", "exit_code": 128, "args": ["status"]},
        {"command": "git", "exit_code": 128, "stderr_head": ""},
        {"command": "git", "exit_code": 128, "stderr_head": "한" * 171},
        {"command": "git", "exit_code": 128, "stderr_head": "x" * 513},
    ],
)
def test_malformed_command_failure_detail_fails_closed(
    launcher: ModuleType,
    tmp_path: Path,
    detail: dict[str, object],
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "status", "--task", TASK_ID)
    runner.control_results[command] = launcher.CommandResult(
        1,
        b"",
        json.dumps({"error": {"code": "COMMAND_FAILED", "detail": detail}}).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


def test_command_failure_detail_round_trips_exact_512_utf8_bytes(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "status", "--task", TASK_ID)
    stderr_head = "한" * 170 + "ab"
    detail = {"command": "git", "exit_code": 128, "stderr_head": stderr_head}
    runner.control_results[command] = launcher.CommandResult(
        1,
        b"",
        json.dumps({"error": {"code": "COMMAND_FAILED", "detail": detail}}).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert json.loads(result.stderr)["error"]["detail"] == detail
    assert len(stderr_head.encode("utf-8")) == 512


def test_only_command_failed_may_project_detail(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "status", "--task", TASK_ID)
    runner.control_results[command] = launcher.CommandResult(
        1,
        b"",
        b'{"error":{"code":"FUTURE_STABLE_ERROR","detail":{"command":"git","exit_code":128}}}\n',
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


def test_command_failure_detail_remains_subject_to_sensitive_output_scan(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "status", "--task", TASK_ID)
    runner.control_results[command] = launcher.CommandResult(
        1,
        b"",
        json.dumps({
            "error": {
                "code": "COMMAND_FAILED",
                "detail": {"command": "git", "exit_code": 128, "stderr_head": PROJECT_TOKEN},
            },
        }).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "SENSITIVE_OUTPUT_REJECTED"}}
    assert PROJECT_TOKEN.encode() not in result.stderr


@pytest.mark.parametrize(
    ("command", "payload"),
    [
        (
            ("board", "status"),
            {
                "command": "board status",
                "result": {"boards": [], "total_boards": 0, "truncated": False},
            },
        ),
        (
            ("board", "status", "board-alpha"),
            {
                "command": "board status",
                "result": {
                    "boards": [
                        {
                            "board_id": "board-alpha",
                            "description": "PIM target",
                            "interfaces": [{"type": "serial", "address": "/dev/ttyUSB0"}],
                            "holders": [],
                            "reservations": [],
                            "truncated": False,
                        }
                    ]
                },
            },
        ),
        (
            (
                "board", "acquire", "board-alpha", "--mode", "exclusive",
                "--for", "30m", "--session", "session-a", "--purpose", "deploy",
            ),
            {
                "command": "board acquire",
                "result": {
                    "holder": {
                        "board_id": "board-alpha",
                        "holder_id": "hld-01a0930d-4df3-7035-88ca-6fd3095a50ae",
                        "session": "session-a",
                        "mode": "exclusive",
                        "purpose": "deploy",
                        "acquired_at": "2026-09-12T02:00:00.000Z",
                        "granted_until": "2026-09-12T02:30:00.000Z",
                        "liveness_tracked": False,
                    },
                    "shortened": False,
                    "evicted_expired": [],
                    "cross_session": False,
                },
            },
        ),
    ],
)
def test_board_json_commands_use_config_only_environment_without_credentials(
    launcher: ModuleType,
    tmp_path: Path,
    command: tuple[str, ...],
    payload: dict[str, object],
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(payload, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 0
    assert json.loads(result.stdout) == payload
    assert len(runner.calls) == 1
    child_environment = runner.calls[0]["env"]
    assert isinstance(child_environment, dict)
    assert set(child_environment).isdisjoint(
        {"GH_TOKEN", "GITHUB_TOKEN", "GH_PROJECT_TOKEN", "GH_REPO_TOKEN", "NOTION_API_KEY"}
    )
    assert child_environment["JHW_CONTROL_STATE_DIR"] == CONFIG_VALUES["JHW_CONTROL_STATE_DIR"]


def test_board_status_accepts_holder_without_optional_overstay(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("board", "status", "board-alpha")
    payload = {
        "command": "board status",
        "result": {
            "boards": [
                {
                    "board_id": "board-alpha",
                    "interfaces": [{"type": "serial", "address": "/dev/ttyUSB0"}],
                    "holders": [
                        {
                            "holder_id": "hld-01a0930d-4df3-7035-88ca-6fd3095a50ae",
                            "session": "session-a",
                            "mode": "exclusive",
                            "purpose": "deploy",
                            "acquired_at": "2026-09-12T02:00:00.000Z",
                            "granted_until": "2026-09-12T02:30:00.000Z",
                            "liveness": "alive",
                            "expired": False,
                            "extended_after_expiry": 0,
                        }
                    ],
                    "reservations": [],
                    "truncated": False,
                }
            ]
        },
    }
    runner.control_results[command] = launcher.CommandResult(
        0,
        json.dumps(payload, separators=(",", ":")).encode() + b"\n",
        b"",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 0
    assert json.loads(result.stdout) == payload


def test_board_conflict_coordinates_survive_secure_projection(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = (
        "board", "acquire", "board-alpha", "--mode", "exclusive",
        "--for", "30m", "--session", "session-a", "--purpose", "deploy",
    )
    conflict = {
        "board_id": "board-alpha",
        "holder_id": "hld-01a0930d-4df3-7035-88ca-6fd3095a50ae",
        "mode": "exclusive",
        "purpose": "other-session",
        "granted_until": "2026-09-12T02:30:00.000Z",
    }
    runner.control_results[command] = launcher.CommandResult(
        4,
        b"",
        json.dumps({
            "error": {
                "code": "BOARD_BUSY",
                "reason": "exclusive_holder",
                "conflicting_board": conflict,
            }
        }).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 4
    assert json.loads(result.stderr) == {
        "error": {
            "code": "BOARD_BUSY",
            "reason": "exclusive_holder",
            "conflicting_board": conflict,
        }
    }


def test_board_with_uses_config_only_streaming_environment_and_preserves_exit(
    launcher: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = FakeCommandRunner(launcher)
    calls: list[dict[str, object]] = []

    def fake_streaming(argv, *, env):
        calls.append({"argv": tuple(argv), "env": dict(env)})
        return 23

    monkeypatch.setattr(launcher, "run_streaming", fake_streaming, raising=False)
    command = [
        "board", "with", "board-alpha", "--mode", "exclusive", "--for", "30m",
        "--session", "session-a", "--purpose", "deploy", "--", "/usr/bin/false",
    ]

    result = run_secure(launcher, tmp_path, command, runner)

    assert result == launcher.ProgramResult(23)
    assert len(calls) == 1
    assert calls[0]["argv"] == (runner.tools.node, runner.tools.control, *command)
    stream_environment = calls[0]["env"]
    assert isinstance(stream_environment, dict)
    assert set(stream_environment).isdisjoint(
        {"GH_TOKEN", "GITHUB_TOKEN", "GH_PROJECT_TOKEN", "GH_REPO_TOKEN", "NOTION_API_KEY"}
    )
    assert runner.calls == []


@pytest.mark.parametrize("returncode", [1, 2, 4, 75, 78])
@pytest.mark.parametrize("argv", [
    ["preflight"],
    ["portfolio", "status"],
    ["task", "start"],
    ["task", "status", "--task", TASK_ID],
    ["task", "finish", "--task", TASK_ID, "--claim", CLAIM_ID, "--status", "handoff"],
])
def test_stable_downstream_error_code_preserves_any_allowed_exit(
    launcher: ModuleType,
    tmp_path: Path,
    argv: list[str],
    returncode: int,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.control_results[tuple(argv)] = launcher.CommandResult(
        returncode,
        b"",
        b'{"error":{"code":"FUTURE_STABLE_ERROR"}}\n',
    )
    if argv[:2] in [["task", "start"], ["task", "finish"]]:
        runner.control_results[("preflight",)] = launcher.CommandResult(0, PREFLIGHT_OUTPUT, b"")

    result = run_secure(launcher, tmp_path, argv, runner)

    assert result.returncode == returncode
    assert json.loads(result.stderr) == {"error": {"code": "FUTURE_STABLE_ERROR"}}


def test_task_finish_error_preserves_outer_warnings(launcher: ModuleType, tmp_path: Path) -> None:
    runner = FakeCommandRunner(launcher)
    payload = {
        "error": {"code": "WORKTREE_DIRTY", "reason": "handoff_copy_not_plain_file"},
        "journal_warning": {"code": "JOURNAL_WRITE_FAILED"},
        "registration_record_warning": {"code": "REGISTRATION_RECORD_UNREADABLE"},
    }
    runner.control_results[FINISH_REQUEST] = launcher.CommandResult(
        1, b"", json.dumps(payload, separators=(",", ":")).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(FINISH_REQUEST), runner)

    assert result.returncode == 1
    assert json.loads(result.stderr) == payload


@pytest.mark.parametrize(
    "argv",
    [
        [], ["--help"], ["task"], ["task", "cancel"], ["task", "switch"],
        ["board", "release"], ["project", "register"],
    ],
)
def test_non_allowlisted_command_stops_before_config_or_provider(
    launcher: ModuleType,
    tmp_path: Path,
    argv: list[str],
) -> None:
    runner = FakeCommandRunner(launcher)

    result = launcher.run_program(
        argv,
        home=tmp_path / "missing",
        environment={},
        uid=os.getuid(),
        command_runner=runner,
        tools=runner.tools,
    )

    assert result.returncode == 2
    assert json.loads(result.stderr) == {"error": {"code": "INVALID_ARGUMENT"}}
    assert runner.calls == []


def test_hidden_preflight_failure_preserves_safe_result_and_skips_task(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    failure = launcher.CommandResult(
        78,
        b"",
        b'{"error":{"code":"PREFLIGHT_UNAVAILABLE"}}\n',
    )
    runner.control_results[("preflight",)] = failure

    result = run_secure(
        launcher,
        tmp_path,
        ["task", "start", "--issue", "https://example.test/issues/28"],
        runner,
    )

    assert result == launcher.ProgramResult(failure.returncode, failure.stdout, failure.stderr)
    assert [call["argv"][2:] for call in runner.calls[4:]] == [("preflight",)]


def test_child_stderr_and_exit_are_preserved(launcher: ModuleType, tmp_path: Path) -> None:
    runner = FakeCommandRunner(launcher)
    expected = launcher.CommandResult(75, b"", b'{"error":{"code":"LOCK_BUSY"}}\n')
    runner.control_results[("preflight",)] = expected

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result == launcher.ProgramResult(75, expected.stdout, expected.stderr)


@pytest.mark.parametrize("canary_kind", ["project", "repository", "notion", "config", "gh-store"])
def test_sensitive_child_output_is_replaced_with_fixed_error(
    launcher: ModuleType,
    tmp_path: Path,
    canary_kind: str,
) -> None:
    runner = FakeCommandRunner(launcher)
    canaries = {
        "project": PROJECT_TOKEN,
        "repository": REPOSITORY_TOKEN,
        "notion": NOTION_TOKEN,
        "config": str(tmp_path / ".config" / "jhw-control" / "control.env"),
        "gh-store": str(tmp_path / ".config" / "gh"),
    }
    runner.control_results[("preflight",)] = launcher.CommandResult(
        0,
        f"unsafe={canaries[canary_kind]}\n".encode(),
        b"",
    )

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    combined = result.stdout + result.stderr
    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "SENSITIVE_OUTPUT_REJECTED"}}
    assert canaries[canary_kind].encode() not in combined


@pytest.mark.parametrize(
    "encoding",
    [
        "json-escaped",
        "base64",
        "unpadded-base64",
        "uppercase-hex",
        "mixed-case-hex",
        "lowercase-percent",
        "mixed-case-percent",
        "url-quoted-path",
        "lowercase-url-quoted-path",
        "mixed-case-url-quoted-path",
        "reverse-stream-split",
    ],
)
def test_encoded_or_cross_stream_secret_is_rejected(
    launcher: ModuleType,
    tmp_path: Path,
    encoding: str,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "start", "--issue", "https://example.test/issues/28")
    protected = PROJECT_TOKEN
    placeholder = b"ENCODED_CANARY_PLACEHOLDER"
    if encoding == "json-escaped":
        encoded = "".join(f"\\u{ord(character):04x}" for character in PROJECT_TOKEN).encode()
    elif encoding == "base64":
        encoded = base64.b64encode(PROJECT_TOKEN.encode())
    elif encoding == "unpadded-base64":
        encoded = base64.b64encode(NOTION_TOKEN.encode()).rstrip(b"=")
        protected = NOTION_TOKEN
    elif encoding == "uppercase-hex":
        encoded = PROJECT_TOKEN.encode().hex().upper().encode()
    elif encoding == "mixed-case-hex":
        index = 0

        def alternate_hex_case(match: re.Match[bytes]) -> bytes:
            nonlocal index
            index += 1
            return match.group(0).upper() if index % 2 else match.group(0)

        encoded = re.sub(rb"[a-f]", alternate_hex_case, PROJECT_TOKEN.encode().hex().encode())
    elif encoding == "lowercase-percent":
        encoded = b"".join(f"%{byte:02x}".encode() for byte in PROJECT_TOKEN.encode())
    elif encoding == "mixed-case-percent":
        chunks = [f"%{byte:02X}".encode() for byte in PROJECT_TOKEN.encode()]
        encoded = b"".join(chunk.lower() if index % 2 else chunk for index, chunk in enumerate(chunks))
    elif encoding in {"url-quoted-path", "lowercase-url-quoted-path", "mixed-case-url-quoted-path"}:
        protected = str(tmp_path / ".config" / "jhw-control" / "control.env")
        encoded = quote_from_bytes(protected.encode(), safe="").encode()
        if encoding == "lowercase-url-quoted-path":
            encoded = encoded.replace(b"%2F", b"%2f")
        elif encoding == "mixed-case-url-quoted-path":
            index = 0

            def alternate_escape_case(match: re.Match[bytes]) -> bytes:
                nonlocal index
                index += 1
                return match.group(0).lower() if index % 2 else match.group(0).upper()

            encoded = re.sub(rb"%[0-9A-F]{2}", alternate_escape_case, encoded)
    else:
        command = ("preflight",)
        midpoint = len(PROJECT_TOKEN) // 2
        runner.control_results[command] = launcher.CommandResult(
            0,
            PROJECT_TOKEN[midpoint:].encode(),
            PROJECT_TOKEN[:midpoint].encode(),
        )
        encoded = b""

    if command[0] == "task":
        payload = json.loads(runner.control_results[command].stdout)
        payload["result"]["latest_handoff"] = {
            "handoff_pointer": f"handoffs/{TASK_ID}/{CLAIM_ID}.md",
            "claim_id": CLAIM_ID,
            "generated_at": "2026-08-26T00:01:00Z",
            "sections": {
                "Progress Since Last Checkpoint": "implemented",
                "Git State": placeholder.decode(),
                "Validation Performed": "tests pass",
                "Failures and Uncertainty": "none",
                "Session-Local Next Step": "continue",
                "Related ADR and Evidence": "design doc",
            },
            "truncated": False,
        }
        result_bytes = json.dumps(payload, separators=(",", ":")).encode().replace(placeholder, encoded) + b"\n"
        runner.control_results[command] = launcher.CommandResult(0, result_bytes, b"")

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "SENSITIVE_OUTPUT_REJECTED"}}
    assert protected.encode() not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "argv",
    [
        [
            "task", "start", "--resolve-from-checkout", "true",
            "--repo-path", "/fixture/source",
            "--issue-url", "https://github.com/example/control/issues/28",
            "--issue-node-id", "I_kwDOControl28",
            "--issue-revision", "issue-revision-28",
            "--session", "codex-resolved-formal",
        ],
        [
            "task", "start", "--resolve-from-checkout", "true",
            "--repo-path", "/fixture/source",
            "--temp-alias", "control-resolver",
            "--goal", "resolve checkout coordinates",
            "--done", "unique Project selected",
            "--scope", "Task registration",
            "--session", "codex-resolved-temporary",
        ],
    ],
)
def test_resolver_start_forwards_complete_registration_argv(
    launcher: ModuleType,
    tmp_path: Path,
    argv: list[str],
) -> None:
    runner = FakeCommandRunner(launcher)
    raw_upstream = runner.control_results[
        ("task", "start", "--issue", "https://example.test/issues/28")
    ]
    runner.control_results[tuple(argv)] = raw_upstream

    result = run_secure(launcher, tmp_path, argv, runner)

    assert result.returncode == 0
    assert json.loads(result.stdout) == {
        "command": "task start",
        "result": {
            "branch": TASK_BRANCH,
            "claim_id": CLAIM_ID,
            "task_id": TASK_ID,
            "worktree_ref": WORKTREE_REF,
        },
    }
    assert [call["argv"][2:] for call in runner.calls[4:]] == [
        ("preflight",), tuple(argv),
    ]


@pytest.mark.parametrize(
    ("argv", "code", "returncode"),
    [
        (["preflight"], "SENSITIVE_OUTPUT_REJECTED", 78),
        (["preflight"], "UNSAFE_STATE_PATH", 78),
        (["preflight"], "REPOSITORY_IDENTITY_MISMATCH", 78),
        (["preflight"], "PROJECT_NOT_FOUND", 78),
        (["preflight"], "PROJECT_CHANGED_DURING_READ", 78),
        (["preflight"], "INCOMPLETE_PROJECT_FIELD_READ", 78),
        (["preflight"], "INVALID_PROJECT_MUTATION", 78),
        (["portfolio", "status"], "SENSITIVE_OUTPUT_REJECTED", 1),
        (["portfolio", "status"], "INVALID_PREFLIGHT_ITEM", 1),
        (["portfolio", "status"], "INVALID_PROJECT_RECORD", 1),
        (["portfolio", "status"], "REPOSITORY_NOT_FOUND", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "SENSITIVE_OUTPUT_REJECTED", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "INVALID_ISSUE_RESPONSE", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "INVALID_REPOSITORY_RESPONSE", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "INVALID_CHECKOUT_ORIGIN", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "INVALID_CLOCK", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "INVALID_CLAIM", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "TASK_CONTRACT_REQUIRED", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "TASK_CONTRACT_MISMATCH", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "TASK_CONTRACT_ACTIVE", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "UNSAFE_WORKTREE_PATH", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "INVALID_PROJECT_RESPONSE", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "PROJECT_NOT_FOUND", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "PROJECT_NOT_PRIVATE", 78),
        (["task", "start", "--issue", "https://example.test/issues/28"], "PROJECT_CHANGED_DURING_READ", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "INCOMPLETE_PROJECT_READ", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "INVALID_PREFLIGHT_ITEM", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "INVALID_PROJECT_RECORD", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "DUPLICATE_PROJECT_ITEM", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "DUPLICATE_PROJECT_RECORD", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "REGISTRY_ROOT_MISMATCH", 1),
        (["task", "start", "--issue", "https://example.test/issues/28"], "AMBIGUOUS_REGISTRY_REMOTE", 78),
        (["task", "start", "--issue", "https://example.test/issues/28"], "REGISTRY_REMOTE_NOT_SSH", 78),
        (["task", "start", "--issue", "https://example.test/issues/28"], "REGISTRY_REMOTE_MISMATCH", 78),
        (["task", "start", "--resolve-from-checkout", "true"], "PROJECT_REPOSITORY_NOT_FOUND", 1),
        (["task", "start", "--resolve-from-checkout", "true"], "PROJECT_REPOSITORY_AMBIGUOUS", 1),
    ],
)
def test_reachable_command_errors_are_preserved(
    launcher: ModuleType,
    tmp_path: Path,
    argv: list[str],
    code: str,
    returncode: int,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.control_results[tuple(argv)] = launcher.CommandResult(
        returncode,
        b"",
        json.dumps({"error": {"code": code}}, separators=(",", ":")).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, argv, runner)

    assert result.returncode == returncode
    assert json.loads(result.stderr) == {"error": {"code": code}}


def test_error_preserves_only_canonical_workflow_coordinates(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "child-start", "--parent", OTHER_TASK_ID)
    upstream_error = {
        "code": "TASK_SESSION_BUSY",
        "reason": "session_busy",
        "retained_claim": {
            "task_id": TASK_ID,
            "claim_id": CLAIM_ID,
            "state": "released",
            "host": "drop-me",
        },
        "retained_task": {"task_id": TASK_ID, "alias": "drop-me"},
        "diagnostic": "drop-me",
    }
    runner.control_results[command] = launcher.CommandResult(
        4, b"", json.dumps({"error": upstream_error}).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 4
    assert json.loads(result.stderr) == {
        "error": {
            "code": "TASK_SESSION_BUSY",
            "reason": "session_busy",
            "retained_claim": {
                "task_id": TASK_ID,
                "claim_id": CLAIM_ID,
                "state": "released",
            },
            "retained_task": {"task_id": TASK_ID},
        },
    }


@pytest.mark.parametrize(
    "change",
    [
        {"branch": "task/different"},
        {"worktree_ref": "/tmp/not-a-coordinate"},
        {"branch": "task/ffffffffffff-other", "worktree_ref": "wt-ffffffffffff-other"},
        {"started_at": "2026-02-30T00:00:00Z"},
        {"host": 1},
        {"host": ""},
        {"host": "build\nhost"},
        {"host": "é" * 128},
    ],
)
def test_task_conflict_error_requires_canonical_consistent_coordinates(
    launcher: ModuleType,
    tmp_path: Path,
    change: dict[str, object],
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "start", "--issue", "https://example.test/issues/28")
    conflict = {
        "task_id": TASK_ID,
        "claim_id": CLAIM_ID,
        "host": "build-1",
        "branch": TASK_BRANCH,
        "worktree_ref": WORKTREE_REF,
        "started_at": "2026-08-26T00:00:00Z",
        **change,
    }
    runner.control_results[command] = launcher.CommandResult(
        4,
        b"",
        json.dumps(
            {"error": {"code": "TASK_ALREADY_CLAIMED", "conflicting_claim": conflict}},
            separators=(",", ":"),
        ).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


def test_task_conflict_preserves_the_canonical_host_coordinate(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "start", "--issue", "https://example.test/issues/28")
    conflict = {
        "task_id": TASK_ID,
        "claim_id": CLAIM_ID,
        "host": "other-build-host",
        "session_id": "drop-internal-session",
        "branch": TASK_BRANCH,
        "worktree_ref": WORKTREE_REF,
        "started_at": "2026-08-26T00:00:00Z",
    }
    runner.control_results[command] = launcher.CommandResult(
        4,
        b"",
        json.dumps(
            {"error": {"code": "TASK_ALREADY_CLAIMED", "conflicting_claim": conflict}},
            separators=(",", ":"),
        ).encode()
        + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 4
    assert json.loads(result.stderr) == {
        "error": {
            "code": "TASK_ALREADY_CLAIMED",
            "conflicting_claim": {
                "task_id": TASK_ID,
                "claim_id": CLAIM_ID,
                "host": "other-build-host",
                "branch": TASK_BRANCH,
                "worktree_ref": WORKTREE_REF,
                "started_at": "2026-08-26T00:00:00Z",
            },
        }
    }


@pytest.mark.parametrize(
    "details",
    [
        {"retained_claim": {"task_id": "not-a-task", "claim_id": CLAIM_ID, "state": "active"}},
        {"retained_claim": {"task_id": TASK_ID, "claim_id": "not-a-claim", "state": "active"}},
        {"retained_claim": {"task_id": TASK_ID, "claim_id": CLAIM_ID, "state": "unknown"}},
        {"retained_task": {"task_id": "not-a-task"}},
        {
            "conflicting_claim": {
                "task_id": "not-a-task",
                "claim_id": CLAIM_ID,
                "host": "build-1",
                "branch": TASK_BRANCH,
                "worktree_ref": WORKTREE_REF,
                "started_at": "2026-08-26T00:00:00Z",
            },
        },
        {
            "conflicting_claim": {
                "task_id": TASK_ID,
                "claim_id": "not-a-claim",
                "host": "build-1",
                "branch": TASK_BRANCH,
                "worktree_ref": WORKTREE_REF,
                "started_at": "2026-08-26T00:00:00Z",
            },
        },
        {
            "conflicting_claim": {
                "task_id": TASK_ID,
                "claim_id": CLAIM_ID,
                "branch": TASK_BRANCH,
                "worktree_ref": WORKTREE_REF,
                "started_at": "2026-08-26T00:00:00Z",
            },
        },
    ],
)
def test_error_rejects_invalid_retained_or_conflict_coordinates(
    launcher: ModuleType,
    tmp_path: Path,
    details: dict[str, object],
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "status", "--task", TASK_ID)
    runner.control_results[command] = launcher.CommandResult(
        1,
        b"",
        json.dumps({"error": {"code": "FUTURE_STABLE_ERROR", **details}}).encode() + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize(
    ("code", "details", "returncode"),
    [
        (
            "TASK_ALREADY_CLAIMED",
            {
                "conflicting_claim": {
                    "task_id": OTHER_TASK_ID,
                    "claim_id": CLAIM_ID,
                    "host": "other-build-host",
                    "branch": OTHER_TASK_BRANCH,
                    "worktree_ref": OTHER_WORKTREE_REF,
                    "started_at": "2026-08-26T00:00:00Z",
                }
            },
            4,
        ),
        (
            "TASK_START_FAILED",
            {
                "retained_claim": {
                    "task_id": OTHER_TASK_ID,
                    "claim_id": CLAIM_ID,
                    "state": "active",
                }
            },
            1,
        ),
    ],
)
def test_task_error_claims_are_bound_to_an_explicit_task_request(
    launcher: ModuleType,
    tmp_path: Path,
    code: str,
    details: dict[str, object],
    returncode: int,
) -> None:
    runner = FakeCommandRunner(launcher)
    command = ("task", "start", "--task", TASK_ID)
    runner.control_results[command] = launcher.CommandResult(
        returncode,
        b"",
        json.dumps(
            {"error": {"code": code, **details}},
            separators=(",", ":"),
        ).encode()
        + b"\n",
    )

    result = run_secure(launcher, tmp_path, list(command), runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


def test_worktree_repo_and_ssh_paths_are_protected(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    repo_path = tmp_path / "checkout"
    socket_path = tmp_path / "agent.sock"
    with socket.socket(socket.AF_UNIX) as agent:
        agent.bind(str(socket_path))
        cases = [
            (CONFIG_VALUES["JHW_WORKTREE_ROOT"], {}, ["preflight"]),
            (
                str(repo_path),
                {},
                ["task", "start", "--repo-path", str(repo_path)],
            ),
            (str(socket_path), {"SSH_AUTH_SOCK": str(socket_path)}, ["preflight"]),
        ]
        for leaked, extra_environment, argv in cases:
            runner.control_results[("preflight",)] = launcher.CommandResult(
                0,
                f"unsafe={leaked}\n".encode(),
                b"",
            )
            result = run_secure(
                launcher,
                tmp_path,
                argv,
                runner,
                environment=extra_environment,
            )
            assert result.returncode == 78
            assert json.loads(result.stderr) == {
                "error": {"code": "SENSITIVE_OUTPUT_REJECTED"}
            }


def test_identical_project_and_repository_tokens_stop_before_child(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    gh_payload = json.loads(runner.gh_result.stdout)
    gh_payload["hosts"]["github.com"][0]["token"] = PROJECT_TOKEN
    runner.gh_result = launcher.CommandResult(0, json.dumps(gh_payload).encode(), b"")

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CREDENTIALS_NOT_SEPARATE"}}
    assert len(runner.calls) == 4
    assert PROJECT_TOKEN.encode() not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("keyring_patch", "expected_code"),
    [
        ({"backend": "keyring.backends.fail.Keyring"}, "OS_CREDENTIAL_STORE_UNAVAILABLE"),
        ({"project": ""}, "PROJECT_CREDENTIAL_UNAVAILABLE"),
        ({"notion": ""}, "NOTION_CREDENTIAL_UNAVAILABLE"),
    ],
)
def test_keyring_provenance_or_missing_secret_fails_closed(
    launcher: ModuleType,
    tmp_path: Path,
    keyring_patch: dict[str, str],
    expected_code: str,
) -> None:
    runner = FakeCommandRunner(launcher)
    payload = json.loads(runner.keyring_result.stdout)
    payload.update(keyring_patch)
    runner.keyring_result = launcher.CommandResult(0, json.dumps(payload).encode(), b"")

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    error = json.loads(result.stderr)["error"]
    assert error["code"] == expected_code
    if expected_code == "PROJECT_CREDENTIAL_UNAVAILABLE":
        assert error["action"] == (
            "/usr/bin/python3 -I -m keyring --keyring-backend "
            "keyring.backends.SecretService.Keyring set jhw-control GH_PROJECT_TOKEN"
        )
    elif expected_code == "NOTION_CREDENTIAL_UNAVAILABLE":
        assert error["action"] == (
            "/usr/bin/python3 -I -m keyring --keyring-backend "
            "keyring.backends.SecretService.Keyring set jhw-control NOTION_API_KEY"
        )
    assert len(runner.calls) == 2
    assert PROJECT_TOKEN.encode() not in result.stdout + result.stderr
    assert NOTION_TOKEN.encode() not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload.update({"hosts": {"enterprise.test": payload["hosts"]["github.com"]}}),
        lambda payload: payload["hosts"]["github.com"].append(dict(payload["hosts"]["github.com"][0])),
        lambda payload: payload["hosts"]["github.com"][0].update({"tokenSource": "oauth_token"}),
        lambda payload: payload["hosts"]["github.com"][0].update({"login": "someone-else"}),
        lambda payload: payload["hosts"]["github.com"][0].update({"state": "error"}),
        lambda payload: payload["hosts"]["github.com"][0].update({"active": False}),
    ],
)
def test_github_credential_requires_single_exact_keyring_entry(
    launcher: ModuleType,
    tmp_path: Path,
    mutate,
) -> None:
    runner = FakeCommandRunner(launcher)
    payload = json.loads(runner.gh_result.stdout)
    mutate(payload)
    runner.gh_result = launcher.CommandResult(0, json.dumps(payload).encode(), b"")

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    assert json.loads(result.stderr)["error"]["code"] in {
        "REPOSITORY_CREDENTIAL_NOT_SECURE",
        "REPOSITORY_CREDENTIAL_UNAVAILABLE",
    }
    assert len(runner.calls) == 3
    assert REPOSITORY_TOKEN.encode() not in result.stdout + result.stderr


def test_duplicate_provider_json_keys_fail_closed(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.gh_result = launcher.CommandResult(
        0,
        (
            '{"hosts":{"github.com":[{"active":true,"host":"github.com",'
            '"login":"jhw7500","state":"success","token":"repository-token-1234567890",'
            '"tokenSource":"plaintext","tokenSource":"keyring"}]}}'
        ).encode(),
        b"",
    )

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {
        "error": {
            "action": "gh auth login --hostname github.com --git-protocol ssh --web",
            "code": "REPOSITORY_CREDENTIAL_UNAVAILABLE",
        }
    }


def test_provider_diagnostic_is_never_forwarded(launcher: ModuleType, tmp_path: Path) -> None:
    runner = FakeCommandRunner(launcher)
    diagnostic = f"locked: {PROJECT_TOKEN} at {tmp_path / '.local/share/keyrings'}"
    runner.keyring_result = launcher.CommandResult(1, b"", diagnostic.encode())

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    assert json.loads(result.stderr)["error"]["code"] == "OS_CREDENTIAL_STORE_UNAVAILABLE"
    assert diagnostic.encode() not in result.stdout + result.stderr


def test_locked_store_points_to_the_single_launcher_unlock_command(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.keyring_result = launcher.CommandResult(21, b"", b"private diagnostic")

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {
        "error": {
            "action": "jhw-control-host unlock",
            "code": "OS_CREDENTIAL_STORE_LOCKED",
        }
    }


@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        ("timeout", "CREDENTIAL_PROVIDER_TIMEOUT"),
        ("oversize", "CREDENTIAL_PROVIDER_OUTPUT_TOO_LARGE"),
    ],
)
def test_provider_runtime_failure_is_stable_and_nonleaking(
    launcher: ModuleType,
    tmp_path: Path,
    failure: str,
    expected_code: str,
) -> None:
    runner = FakeCommandRunner(launcher)
    runner.keyring_result = (
        launcher.CommandTimeout()
        if failure == "timeout"
        else launcher.CommandOutputTooLarge()
    )

    result = run_secure(launcher, tmp_path, ["preflight"], runner)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": expected_code}}


def test_bounded_runner_preserves_streams_exit_and_closes_stdin(launcher: ModuleType) -> None:
    result = launcher.run_bounded(
        [
            "/usr/bin/python3",
            "-I",
            "-c",
            "import sys; data=sys.stdin.buffer.read(); "
            "sys.stdout.buffer.write(b'out:'+data); sys.stderr.buffer.write(b'err'); raise SystemExit(75)",
        ],
        env={"PATH": launcher.TRUSTED_PATH},
        timeout_seconds=2,
        max_output_bytes=128,
    )

    assert result == launcher.CommandResult(75, b"out:", b"err")


def test_bounded_runner_stops_timeout_and_output_overflow(launcher: ModuleType) -> None:
    with pytest.raises(launcher.CommandTimeout):
        launcher.run_bounded(
            ["/usr/bin/python3", "-I", "-c", "import time; time.sleep(5)"],
            env={"PATH": launcher.TRUSTED_PATH},
            timeout_seconds=0.05,
            max_output_bytes=128,
        )

    with pytest.raises(launcher.CommandOutputTooLarge):
        launcher.run_bounded(
            ["/usr/bin/python3", "-I", "-c", "import os; os.write(1, b'x' * 1024)"],
            env={"PATH": launcher.TRUSTED_PATH},
            timeout_seconds=2,
            max_output_bytes=32,
        )


def test_bounded_runner_kills_descendant_after_parent_exits(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    marker = tmp_path / "escaped-descendant"
    descendant = (
        "import time; from pathlib import Path; time.sleep(0.4); "
        f"Path({str(marker)!r}).touch()"
    )
    parent = (
        "import subprocess, sys; "
        f"subprocess.Popen(['/usr/bin/python3', '-I', '-c', {descendant!r}]); "
        "raise SystemExit(0)"
    )

    with pytest.raises(launcher.CommandTimeout):
        launcher.run_bounded(
            ["/usr/bin/python3", "-I", "-c", parent],
            env={"PATH": launcher.TRUSTED_PATH},
            timeout_seconds=0.05,
            max_output_bytes=128,
        )
    time.sleep(0.5)

    assert not marker.exists()


def test_bounded_runner_kills_child_after_unexpected_capture_error(
    launcher: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = tmp_path / "child-survived-capture-error"
    child = (
        "import time; from pathlib import Path; time.sleep(0.3); "
        f"Path({str(marker)!r}).touch()"
    )

    def fail_capture_setup(_descriptor: int, _blocking: bool) -> None:
        raise OSError("injected capture failure")

    monkeypatch.setattr(launcher.os, "set_blocking", fail_capture_setup)
    with pytest.raises(OSError):
        launcher.run_bounded(
            ["/usr/bin/python3", "-I", "-c", child],
            env={"PATH": launcher.TRUSTED_PATH},
            timeout_seconds=2,
            max_output_bytes=128,
        )
    time.sleep(0.5)

    assert not marker.exists()


def test_bounded_runner_kills_child_when_selector_construction_fails(
    launcher: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = tmp_path / "child-survived-selector-error"
    child = (
        "import time; from pathlib import Path; time.sleep(0.3); "
        f"Path({str(marker)!r}).touch()"
    )

    def fail_selector():
        raise OSError("injected selector construction failure")

    monkeypatch.setattr(launcher.selectors, "DefaultSelector", fail_selector)
    with pytest.raises(OSError):
        launcher.run_bounded(
            ["/usr/bin/python3", "-I", "-c", child],
            env={"PATH": launcher.TRUSTED_PATH},
            timeout_seconds=2,
            max_output_bytes=128,
        )
    time.sleep(0.5)

    assert not marker.exists()


def test_bounded_runner_kills_child_on_async_exception_immediately_after_popen(
    launcher: ModuleType,
    tmp_path: Path,
) -> None:
    marker = tmp_path / "child-survived-post-popen-exception"
    child = (
        "import time; from pathlib import Path; time.sleep(0.3); "
        f"Path({str(marker)!r}).touch()"
    )
    injected = False

    def interrupt_after_popen(frame, event, arg):
        nonlocal injected
        if (
            not injected
            and event == "line"
            and frame.f_code is launcher.run_bounded.__code__
            and frame.f_locals.get("process") is not None
        ):
            injected = True
            raise RuntimeError("injected post-Popen async exception")
        return interrupt_after_popen

    sys.settrace(interrupt_after_popen)
    try:
        with pytest.raises(RuntimeError, match="post-Popen"):
            launcher.run_bounded(
                ["/usr/bin/python3", "-I", "-c", child],
                env={"PATH": launcher.TRUSTED_PATH},
                timeout_seconds=2,
                max_output_bytes=128,
            )
    finally:
        sys.settrace(None)
    time.sleep(0.5)

    assert injected
    assert not marker.exists()


@pytest.mark.parametrize("unsafe", ["group-writable-file", "writable-parent"])
def test_rejects_executable_writable_by_other_principals(
    launcher: ModuleType,
    tmp_path: Path,
    unsafe: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = tmp_path / "tools"
    parent.mkdir(mode=0o700)
    executable = parent / "tool"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o775 if unsafe == "group-writable-file" else 0o755)
    if unsafe == "group-writable-file":
        monkeypatch.setattr(launcher, "_group_is_private_to_uid", lambda _gid, _uid: False)
    if unsafe == "writable-parent":
        parent.chmod(0o777)

    with pytest.raises(launcher.LauncherError) as caught:
        launcher._validated_executable(executable, uid=os.getuid())

    assert caught.value.code == "CONTROL_UNAVAILABLE"


def test_rejects_writable_fixed_path_entry_even_when_tool_resolves_later(
    launcher: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writable = tmp_path / "writable-bin"
    trusted = tmp_path / "trusted-bin"
    writable.mkdir(mode=0o700)
    trusted.mkdir(mode=0o700)
    tool = trusted / "gh"
    tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    tool.chmod(0o700)
    writable.chmod(0o777)
    monkeypatch.setattr(launcher, "TRUSTED_PATH", f"{writable}:{trusted}")

    with pytest.raises(launcher.LauncherError) as caught:
        launcher._trusted_tool("gh", uid=os.getuid())

    assert caught.value.code == "CONTROL_UNAVAILABLE"


def test_allows_group_write_only_for_current_uid_private_group(
    launcher: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = tmp_path / "private-group-tool"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o775)
    monkeypatch.setattr(launcher, "_group_is_private_to_uid", lambda _gid, _uid: True)

    assert launcher._validated_executable(executable, uid=os.getuid()) == str(executable.resolve())


@pytest.mark.skipif(shutil.which("setfacl") is None, reason="setfacl is unavailable")
@pytest.mark.parametrize("acl_target", ["file", "parent"])
def test_rejects_executable_or_ancestor_with_extended_acl(
    launcher: ModuleType,
    tmp_path: Path,
    acl_target: str,
) -> None:
    parent = tmp_path / "acl-tools"
    parent.mkdir(mode=0o700)
    executable = parent / "tool"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)
    target = executable if acl_target == "file" else parent
    applied = subprocess.run(
        ["setfacl", "-m", "u:nobody:rwx", str(target)],
        text=True,
        capture_output=True,
        check=False,
    )
    if applied.returncode != 0:
        pytest.skip(f"cannot create POSIX ACL fixture: {applied.stderr}")

    with pytest.raises(launcher.LauncherError) as caught:
        launcher._validated_executable(executable, uid=os.getuid())

    assert caught.value.code == "CONTROL_UNAVAILABLE"


def isolated_harness_source(home: Path, call_log: Path, *, preflight_fails: bool) -> str:
    task_output = json.dumps(
        {
            "command": "task start",
            "result": {
                "task": {
                    "task_id": TASK_ID,
                    "kind": "formal",
                    "project_id": "prj-claude-config",
                    "repo_id": "repo-claude-config",
                },
                "claim": {
                    "task_id": TASK_ID,
                    "claim_id": CLAIM_ID,
                    "project_id": "prj-claude-config",
                    "repo_id": "repo-claude-config",
                    "host": "build-1",
                    "branch": TASK_BRANCH,
                    "worktree_ref": WORKTREE_REF,
                    "started_at": "2026-08-26T00:00:00.000Z",
                },
                "branch": TASK_BRANCH,
                "worktree_ref": WORKTREE_REF,
                "reused": False,
            },
        },
        separators=(",", ":"),
    ).encode() + b"\n"
    return f"""
import importlib.util
import json
import os
import sys
from pathlib import Path

script = Path({str(SCRIPT)!r})
spec = importlib.util.spec_from_file_location("isolated_jhw_control_host", script)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)

def reject_host_session_bus(*_args, **_kwargs):
    raise AssertionError("isolated fake-runner harness must not inspect the host session bus")

def deterministic_session_bus(*, uid):
    runtime = f"/run/user/{{uid}}"
    return {{
        "XDG_RUNTIME_DIR": runtime,
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={{runtime}}/bus",
    }}

module._validated_session_bus = reject_host_session_bus
module._session_bus_environment = deterministic_session_bus
tools = module.HostTools("/trusted/python3", "/trusted/gh", "/trusted/node", "/trusted/control")
calls = []

def runner(argv, *, env, timeout_seconds, max_output_bytes, tty_input=False):
    command = tuple(argv)
    if command == (tools.python, "-I", "-c", module.UNLOCK_HELPER, "probe"):
        result = module.CommandResult(
            0,
            b'{{"owner":":1.44","status":"unlocked"}}\\n',
            b"",
        )
    elif command == (tools.python, "-I", "-c", module.KEYRING_HELPER):
        result = module.CommandResult(0, json.dumps({{
            "backend": "keyring.backends.SecretService.Keyring",
            "project": "project-" + "p" * 24,
            "notion": "notion-" + "n" * 24,
        }}).encode(), b"")
    elif command[0] == tools.gh:
        result = module.CommandResult(0, json.dumps({{"hosts": {{"github.com": [{{
            "active": True,
            "host": "github.com",
            "login": "jhw7500",
            "state": "success",
            "token": "repository-" + "r" * 24,
            "tokenSource": "keyring",
        }}]}}}}).encode(), b"")
    else:
        calls.append(list(command[2:]))
        if command[2:] == ("preflight",) and {preflight_fails!r}:
            result = module.CommandResult(78, b"", b'{{"error":{{"code":"PREFLIGHT_UNAVAILABLE"}}}}\\n')
        elif command[2:] == ("preflight",):
            result = module.CommandResult(0, {PREFLIGHT_OUTPUT!r}, b"")
        else:
            result = module.CommandResult(0, {task_output!r}, b"")
    return result

result = module.run_program(
    ["task", "start", "--issue", "https://example.test/issues/28"],
    home=Path({str(home)!r}),
    environment={{"LANG": "C.UTF-8"}},
    uid=os.getuid(),
    command_runner=runner,
    tools=tools,
)
Path({str(call_log)!r}).write_text(json.dumps(calls), encoding="utf-8")
sys.stdout.buffer.write(result.stdout)
sys.stderr.buffer.write(result.stderr)
raise SystemExit(result.returncode)
"""


@pytest.mark.parametrize("preflight_fails", [False, True])
def test_fresh_isolated_process_covers_provider_preflight_and_task(
    tmp_path: Path,
    preflight_fails: bool,
) -> None:
    write_config(tmp_path)
    call_log = tmp_path / "calls.json"
    result = subprocess.run(
        [
            "/usr/bin/python3",
            "-I",
            "-c",
            isolated_harness_source(tmp_path, call_log, preflight_fails=preflight_fails),
        ],
        env={
            "PATH": "/attacker/bin",
            "PYTHONPATH": "/attacker/python",
            "PYTHONHOME": "/attacker/python-home",
            "GH_TOKEN": "ambient-must-not-win",
        },
        text=True,
        capture_output=True,
        check=False,
    )

    assert call_log.exists(), result.stderr
    calls = json.loads(call_log.read_text(encoding="utf-8"))
    if preflight_fails:
        assert result.returncode == 78
        assert result.stdout == ""
        assert json.loads(result.stderr) == {"error": {"code": "PREFLIGHT_UNAVAILABLE"}}
        assert calls == [["preflight"]]
    else:
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["result"] == {
            "task_id": TASK_ID,
            "claim_id": CLAIM_ID,
            "branch": TASK_BRANCH,
            "worktree_ref": WORKTREE_REF,
        }
        assert calls == [
            ["preflight"],
            ["task", "start", "--issue", "https://example.test/issues/28"],
        ]
    assert "ambient-must-not-win" not in result.stdout + result.stderr


def test_global_task_guidance_uses_only_installed_host_launcher() -> None:
    guidance = (REPO / "claude-md" / "global-guidance.md").read_text(encoding="utf-8")
    start = guidance.index("9. **Task 등록 권유")
    task_rule = guidance[start : guidance.index("\n---", start)]

    assert '"$HOME/.local/bin/jhw-control-host" preflight' not in task_rule
    assert '"$HOME/.local/bin/jhw-control-host" task start' in task_rule
    assert '--resolve-from-checkout true' in task_rule
    assert '"$HOME/.local/bin/jhw-control-host" task finish' in task_rule
    assert 'jhw-control-host" portfolio status' not in task_rule
    assert 'jhw-control task start' not in task_rule
    assert 'jhw-control task finish' not in task_rule
    assert 'PROJECT_REPOSITORY_NOT_FOUND' in task_rule
    assert '정확한 Project Record에 Repository를 등록' in task_rule
    assert 'PROJECT_REPOSITORY_AMBIGUOUS' in task_rule
    assert 'Repository 연관을 하나로 축소' in task_rule
    assert 'Project를 임의 선택하거나 explicit mode로 자동 fallback하지 않는다' in task_rule
    assert "control.env" not in task_rule
    assert "source" not in task_rule
    assert "credential" not in task_rule.lower()
    assert "registered" in task_rule
    assert "unregistered" in task_rule
    assert "unknown" in task_rule
    assert "backlog" in task_rule
    assert "GitHub Issue만" in task_rule
    assert "Task/Claim" in task_rule
    assert "기존 GitHub Issue·승인된 계획·Handoff" in task_rule
    assert "아키텍처 작업" in task_rule
    assert "GitHub Issue 생성, Project/Repository 등록, Formal 또는 Temporary Task 시작은 각각 별도의 명시적 사용자 승인" in task_rule
    assert task_rule.index("이미 결정했거나 제외 작업") < task_rule.index("backlog")
    assert task_rule.index("backlog") < task_rule.index("즉시 작업의 unknown")
    assert task_rule.index("즉시 작업의 unknown") < task_rule.index("registered(등록) 저장소")
    assert task_rule.index("registered(등록) 저장소") < task_rule.index("unregistered(미등록) 저장소")


def _readme_inline_code_spans(markdown: str) -> list[str]:
    spans = []
    index = 0
    in_fence = False
    while index < len(markdown):
        if markdown.startswith("```", index):
            in_fence = not in_fence
            index += 3
        elif markdown[index] == "`" and not in_fence:
            end = markdown.find("`", index + 1)
            assert end != -1
            spans.append(markdown[index + 1:end])
            index = end + 1
        else:
            index += 1
    assert not in_fence
    return spans


V7_PRODUCER_ROLLOUT = (
    "`jhw-notion 설치기 v5·v6·v7 호환 배포 → claude-config launcher v7 배포 → clean-shell\n"
    "--contract/preflight → 별도 승인 후 실제 Project 등록`"
)
V7_CONTRACT_JSON = {
    "commands": V7_COMMANDS,
    "credential_policy": "secure-store-only",
    "name": "jhw-control-host",
    "version": 7,
}


def _assert_readme_v7_contract_boundaries(readme: str) -> None:
    outer_start = "<!-- jhw-control-host-v7-operator-contract:start -->"
    outer_end = "<!-- jhw-control-host-v7-operator-contract:end -->"
    inventory_start = "<!-- jhw-control-host-v7-contract:start -->"
    inventory_end = "<!-- jhw-control-host-v7-contract:end -->"

    assert readme.count(outer_start) == 1
    assert readme.count(outer_end) == 1
    assert f"## Project Control Task launcher\n\n{outer_start}" in readme
    assert f"{outer_end}\n\n## MCP 등록 (opt-in)" in readme
    operator_contract = readme.split(outer_start, 1)[1].split(outer_end, 1)[0]

    command_block = operator_contract.split(
        '"$HOME/.local/bin/jhw-control-host" --contract', 1,
    )[1].split("```", 1)[0]
    task_commands = [line.strip() for line in command_block.splitlines() if " task " in line]
    assert task_commands == V4_TASK_COMMAND_LINES
    board_commands = [line.strip() for line in command_block.splitlines() if " board " in line]
    assert board_commands == V5_BOARD_COMMAND_LINES

    assert operator_contract.count(inventory_start) == 1
    assert operator_contract.count(inventory_end) == 1
    inventory = operator_contract.split(inventory_start, 1)[1].split(inventory_end, 1)[0]
    lines = [line for line in inventory.splitlines() if line]
    assert len(lines) == 9
    assert lines[:2] == [
        "| Inventory | Exact v7 values |",
        "| --- | --- |",
    ]
    rows = {}
    for line in lines[2:]:
        match = re.fullmatch(r"\|\s*([^|]+?)\s*\|\s*(.*?)\s*\|", line)
        assert match is not None
        rows[match.group(1)] = match.group(2)
    assert set(rows) == {
        "launcher command families",
        "hidden preflight mutations",
        "read-only without hidden preflight",
        "credential-free board execution",
        "compatibility projections",
        "generic Task results",
        "downstream errors",
    }
    command_families = re.findall(r"`([^`]+)`", rows["launcher command families"])
    assert command_families == V7_COMMANDS
    assert re.findall(r"`([^`]+)`", rows["hidden preflight mutations"]) == [
        "task start", "task child-start", "task contract", "task completion-ready",
        "task promote", "task finish", "task recover --action force-end|takeover|cleanup",
        "repository register", "project register",
    ]
    assert re.findall(r"`([^`]+)`", rows["read-only without hidden preflight"]) == [
        "task status", "task handoff", "task assert-owner", "task recover --action status", "board status",
    ]
    assert re.findall(r"`([^`]+)`", rows["credential-free board execution"]) == [
        "board status", "board acquire", "board with",
    ]
    assert rows["compatibility projections"] == "`task start`, `task finish`, `task child-start`"
    assert rows["generic Task results"] == (
        "canonical JSON object pass-through after common security validation"
    )
    assert rows["downstream errors"] == (
        "code `[A-Z][A-Z0-9_]{1,63}`, optional reason `[a-z][a-z0-9_]{0,63}`, "
        "exit `1|2|4|75|78`"
    )

    inventory_block = operator_contract.split(inventory_start, 1)[1].split(
        inventory_end, 1,
    )[0]
    operator_prose = operator_contract.replace(
        f"{inventory_start}{inventory_block}{inventory_end}",
        "",
        1,
    )
    documented_command_families = set(re.findall(
        r"(?<![A-Za-z0-9_-])(?:jhw-control-host[\"`]?\s+)?"
        r"(unlock|preflight|portfolio\s+[a-z][a-z-]*|task\s+[a-z][a-z-]*|board\s+(?:status|acquire|with)|repository\s+register|project\s+register)"
        r"(?![A-Za-z0-9_-])",
        operator_prose,
    ))
    assert documented_command_families == set(V7_COMMANDS)

    expected_identifier_tokens = {
        "allow_public",
        "branch",
        "board_id",
        "claim_id",
        "command",
        "conflicting_board",
        "conflicting_claim",
        "credential_policy",
        "exit_code",
        "created",
        "gh",
        "host",
        "keyring",
        "name",
        "project_id",
        "project_item_id",
        "repo_id",
        "slug",
        "retained_claim",
        "retained_task",
        "task_id",
        "started_at",
        "stderr_head",
        "source_node_id",
        "worktree_ref",
    }
    documented_identifier_tokens = {
        span
        for span in _readme_inline_code_spans(operator_prose)
        if re.fullmatch(
            r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*(?:=[A-Z][A-Z0-9_]*)?",
            span,
        )
    }
    assert documented_identifier_tokens == expected_identifier_tokens

    for required in (
        "compatibility projections",
        "generic Task results",
        "downstream errors",
        "SENSITIVE_OUTPUT_REJECTED",
        "conflicting_claim",
        "retained_claim",
        "retained_task",
        V7_PRODUCER_ROLLOUT,
        V4_COORDINATE_POLICY,
    ):
        assert required in operator_contract

    contract_json = operator_contract.split("```json\n", 1)[1].split("\n```", 1)[0]
    assert json.loads(contract_json) == V7_CONTRACT_JSON
    assert contract_json == json.dumps(V7_CONTRACT_JSON, separators=(",", ":"))

    assert "v5·v6 계약과 위 exact v7 계약을 함께 수용" in operator_contract
    assert "command family가\n하나라도 빠지거나 임의 command가 추가된 계약" in operator_contract
    assert "v5 commands는 위 v7 목록의 앞 16개, v6 commands는 앞 17개, v7 commands는 18개\n전체" in operator_contract
    assert "exact v5·v6·v7 세 입력을 각각\n수용" in operator_contract
    assert "version과 commands 교차 조합" in operator_contract
    assert "최상위 필드 추가를 각각 거부" in operator_contract
    assert "운영\n배포와 실제 Project 등록은 각각 별도 승인 단계" in operator_contract


def _add_to_v7_contract_section(readme: str, addition: str) -> str:
    marker = "<!-- jhw-control-host-v7-contract:end -->"
    assert readme.count(marker) == 1
    return readme.replace(marker, f"{addition}\n{marker}", 1)


def _add_after_v7_contract_inventory(readme: str, addition: str) -> str:
    marker = "<!-- jhw-control-host-v7-contract:end -->"
    assert readme.count(marker) == 1
    return readme.replace(marker, f"{marker}\n{addition}", 1)


def test_readme_documents_secure_store_only_provision_and_no_migration() -> None:
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    command_block = readme.split('"$HOME/.local/bin/jhw-control-host" --contract', 1)[1].split("```", 1)[0]

    for required in (
        "jhw-control-host",
        "secure-store-only",
        "GH_PROJECT_TOKEN",
        "NOTION_API_KEY",
        "tokenSource=keyring",
        "/usr/bin/python3 -I -m keyring --keyring-backend keyring.backends.SecretService.Keyring",
        "set jhw-control GH_PROJECT_TOKEN",
        "set jhw-control NOTION_API_KEY",
            "gh auth login --hostname github.com --git-protocol ssh --web",
        "Linux Secret Service",
        "현재 UID",
        "0500",
        "--contract",
        "contract v7",
        "preflight",
        "portfolio status",
        "task start",
        "task finish",
        "--resolve-from-checkout true",
        "hidden preflight",
        "generic Task results",
        "jhw-notion 설치기 v5·v6·v7 호환 배포",
    ):
        assert required in readme
    assert "자동 migration하지" in readme
    assert "설치 중 credential" in readme
    for task_subcommand in V4_TASK_SUBCOMMANDS:
        assert f'"$HOME/.local/bin/jhw-control-host" task {task_subcommand}' in command_block
    task_commands = [line.strip() for line in command_block.splitlines() if " task " in line]
    assert task_commands == V4_TASK_COMMAND_LINES
    board_commands = [line.strip() for line in command_block.splitlines() if " board " in line]
    assert board_commands == V5_BOARD_COMMAND_LINES
    assert "jhw-control task" in readme
    assert "canonical JSON object pass-through after common security validation" in readme
    assert "code `[A-Z][A-Z0-9_]{1,63}`, optional reason `[a-z][a-z0-9_]{0,63}`, exit `1|2|4|75|78`" in readme
    assert "`task start`와 `task finish`는 v3 public projection과 caller-coordinate binding을 유지" in readme
    assert "`task child-start`는 `task_id`, `claim_id`, `branch`,\n`worktree_ref` 네 좌표만 반환" in readme
    assert "host는 command별\ncode allowlist나 code-to-exit 표를 복제하지 않습니다" in readme
    assert V7_PRODUCER_ROLLOUT in readme
    assert V4_COORDINATE_POLICY in readme
    _assert_readme_v7_contract_boundaries(readme)

    extra_command = _add_to_v7_contract_section(
        readme,
        "`jhw-control-host task cancel --task <tsk-id>`",
    )
    with pytest.raises(AssertionError):
        _assert_readme_v7_contract_boundaries(extra_command)

    extra_conditional_field = _add_to_v7_contract_section(
        readme,
        "abandoned 결과에는 `release_note`도 반환할 수 있다.",
    )
    with pytest.raises(AssertionError):
        _assert_readme_v7_contract_boundaries(extra_conditional_field)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda readme: _add_after_v7_contract_inventory(
            readme,
            "`jhw-control-host task cancel --task <tsk-id>`",
        ),
        lambda readme: _add_after_v7_contract_inventory(
            readme,
            "abandoned 결과에는 `release_note`도 반환할 수 있다.",
        ),
        lambda readme: _add_after_v7_contract_inventory(
            readme,
            "운영자 note `operator_note`도 required/base output이다.",
        ),
    ],
    ids=["extra-launcher-command", "extra-conditional-field", "extra-required-base-field"],
)
def test_readme_documents_v7_contract_boundaries_rejects_outside_inventory_bypasses(
    mutate,
) -> None:
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    mutated = mutate(readme)

    assert mutated != readme
    with pytest.raises(AssertionError):
        _assert_readme_v7_contract_boundaries(mutated)


def _recovery_guard_fixture() -> dict[str, object]:
    return {
        "transaction_id": "7b13d47a-0d80-4c1e-8882-4e275eb15b40",
        "manifest_sha256": "a" * 64,
        "generation": "01a0930d-4df3-7035-88ca-6fd3095a50ae",
        "armed_at": "2026-11-11T06:00:00.000Z",
        "holder_id": "hld-01a0930d-4df3-7035-88ca-6fd3095a50ae",
        "holder_session": "session-qa",
    }


def _recovery_guard_status_payload(*, detail: bool) -> dict[str, object]:
    board = {
        "board_id": "pim",
        "interfaces": [{"type": "serial", "address": "/dev/ttyUSB0"}],
    }
    if detail:
        board.update({
            "holders": [],
            "reservations": [],
            "truncated": False,
            "recovery_guard": _recovery_guard_fixture(),
        })
        result = {"boards": [board]}
    else:
        board.update({
            "holder_count": 0,
            "reservation_count": 0,
            "expired_holder_count": 0,
            "recovery_guard_armed": True,
        })
        result = {"boards": [board], "total_boards": 1, "truncated": False}
    return {"command": "board status", "result": result}


def _run_recovery_guard_status(launcher, tmp_path, payload, *, detail=True):
    command = ("board", "status", "pim") if detail else ("board", "status")
    runner = FakeCommandRunner(launcher)
    runner.control_results[command] = launcher.CommandResult(
        0, json.dumps(payload).encode() + b"\n", b"",
    )
    result = run_secure(launcher, tmp_path, list(command), runner)
    assert len(runner.calls) == 1
    assert set(runner.calls[0]["env"]).isdisjoint(
        {"GH_TOKEN", "GITHUB_TOKEN", "GH_PROJECT_TOKEN", "GH_REPO_TOKEN", "NOTION_API_KEY"}
    )
    return result


@pytest.mark.parametrize(
    "kind",
    ["detail-null", "detail-armed", "summary-unarmed", "summary-armed",
     "legacy-detail", "legacy-summary"],
)
def test_board_status_recovery_guard_fields_round_trip(launcher, tmp_path, kind):
    detail = kind.startswith("detail-") or kind == "legacy-detail"
    payload = _recovery_guard_status_payload(detail=detail)
    board = payload["result"]["boards"][0]
    if kind == "detail-null":
        board["recovery_guard"] = None
    elif kind == "summary-unarmed":
        board["recovery_guard_armed"] = False
    elif kind.startswith("legacy-"):
        del board["recovery_guard" if detail else "recovery_guard_armed"]

    result = _run_recovery_guard_status(launcher, tmp_path, payload, detail=detail)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == payload


@pytest.mark.parametrize("value", [None, 0, 1, "true", [], {}])
def test_board_status_recovery_guard_armed_requires_boolean(launcher, tmp_path, value):
    payload = _recovery_guard_status_payload(detail=False)
    payload["result"]["boards"][0]["recovery_guard_armed"] = value

    result = _run_recovery_guard_status(launcher, tmp_path, payload, detail=False)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize("value", [False, True, 0, 1, "", "armed", []])
def test_board_status_recovery_guard_requires_null_or_object(launcher, tmp_path, value):
    payload = _recovery_guard_status_payload(detail=True)
    payload["result"]["boards"][0]["recovery_guard"] = value

    result = _run_recovery_guard_status(launcher, tmp_path, payload)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize("field", list(_recovery_guard_fixture()))
def test_board_status_recovery_guard_requires_every_public_field(launcher, tmp_path, field):
    payload = _recovery_guard_status_payload(detail=True)
    del payload["result"]["boards"][0]["recovery_guard"][field]

    result = _run_recovery_guard_status(launcher, tmp_path, payload)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize("field", ["token", "token_sha256", "board_id", "proof_path"])
def test_board_status_recovery_guard_rejects_private_or_unknown_fields(launcher, tmp_path, field):
    payload = _recovery_guard_status_payload(detail=True)
    payload["result"]["boards"][0]["recovery_guard"][field] = "must-not-project"

    result = _run_recovery_guard_status(launcher, tmp_path, payload)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}
    assert b"must-not-project" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("transaction_id", "7B13D47A-0D80-4C1E-8882-4E275EB15B40"),
        ("transaction_id", "7b13d47a-0d80-0c1e-8882-4e275eb15b40"),
        ("transaction_id", "7b13d47a-0d80-9c1e-8882-4e275eb15b40"),
        ("transaction_id", "7b13d47a-0d80-4c1e-7882-4e275eb15b40"),
        ("transaction_id", None),
        ("generation", "not-a-uuid"),
        ("generation", 7),
        ("manifest_sha256", "A" * 64),
        ("manifest_sha256", "g" * 64),
        ("manifest_sha256", "a" * 63),
        ("manifest_sha256", "a" * 65),
        ("manifest_sha256", "a" * 64 + "\n"),
        ("manifest_sha256", None),
        ("armed_at", "2026-11-11T06:00:00"),
        ("armed_at", "2026-02-30T06:00:00Z"),
        ("armed_at", "2026-11-11T25:00:00Z"),
        ("armed_at", 0),
        ("holder_id", "hld-01a0930d-4df3-4035-88ca-6fd3095a50ae"),
        ("holder_id", "hld-01a0930d-4df3-7035-78ca-6fd3095a50ae"),
        ("holder_id", ""),
        ("holder_session", ""),
        ("holder_session", "a" * 256),
        ("holder_session", "한" * 86),
        ("holder_session", "session\nname"),
        ("holder_session", "session\x00name"),
        ("holder_session", "session\x7fname"),
        ("holder_session", False),
        *[(field, "\ud800") for field in _recovery_guard_fixture()],
    ],
)
def test_board_status_recovery_guard_rejects_malformed_fields(launcher, tmp_path, field, value):
    payload = _recovery_guard_status_payload(detail=True)
    payload["result"]["boards"][0]["recovery_guard"][field] = value

    result = _run_recovery_guard_status(launcher, tmp_path, payload)

    assert result.returncode == 78
    assert json.loads(result.stderr) == {"error": {"code": "CONTROL_OUTPUT_INVALID"}}


@pytest.mark.parametrize("session", ["a" * 255, "한" * 85])
def test_board_status_recovery_guard_preserves_maximum_utf8_session(launcher, tmp_path, session):
    payload = _recovery_guard_status_payload(detail=True)
    payload["result"]["boards"][0]["recovery_guard"]["holder_session"] = session

    result = _run_recovery_guard_status(launcher, tmp_path, payload)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == payload


@pytest.mark.parametrize("version", range(1, 9))
def test_board_status_recovery_guard_accepts_supported_uuid_versions(launcher, tmp_path, version):
    payload = _recovery_guard_status_payload(detail=True)
    guard = payload["result"]["boards"][0]["recovery_guard"]
    guard["transaction_id"] = f"7b13d47a-0d80-{version}c1e-8882-4e275eb15b40"
    guard["generation"] = f"01a0930d-4df3-{version}035-88ca-6fd3095a50ae"
    guard["armed_at"] = "2026-11-11T15:00:00.000+09:00"

    result = _run_recovery_guard_status(launcher, tmp_path, payload)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == payload


@pytest.mark.parametrize("subcommand", ["recovery-inspect", "recovery-arm", "recovery-clear"])
def test_board_status_recovery_guard_support_does_not_expand_commands(launcher, subcommand):
    def forbidden_runner(*args, **kwargs):
        pytest.fail("unsupported recovery commands must not invoke a provider or control")

    result = launcher.run_program(
        ["board", subcommand, "pim"], command_runner=forbidden_runner,
    )

    assert result.returncode == 2
    assert json.loads(result.stderr) == {"error": {"code": "INVALID_ARGUMENT"}}
