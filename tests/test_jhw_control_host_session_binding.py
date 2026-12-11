"""Session pin propagation tests for the host control launcher."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest


REPO = Path(__file__).parents[1]
SCRIPT = REPO / "scripts" / "jhw-control-host.py"
VALID_BINDING = "s-" + ("a" * 32) + ":" + ("b" * 64)


def load_launcher():
    spec = importlib.util.spec_from_file_location("jhw_control_host_session_binding", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def launcher():
    return load_launcher()


def test_child_environment_preserves_valid_runtime_session_binding(launcher, tmp_path):
    credentials = launcher.Credentials(project="project", repository="repo", notion="notion")
    env = launcher._child_environment(
        tmp_path,
        {"LANG": "C.UTF-8", "JHW_RUNTIME_SESSION_BINDING": VALID_BINDING},
        {"JHW_REGISTRY_DIR": "/srv/registry"},
        credentials,
        uid=os.getuid(),
    )

    assert env["JHW_RUNTIME_SESSION_BINDING"] == VALID_BINDING
    assert env["GH_PROJECT_TOKEN"] == "project"
    assert env["GH_REPO_TOKEN"] == "repo"
    assert env["NOTION_API_KEY"] == "notion"


def test_board_environment_preserves_pin_without_forwarding_credentials(launcher, tmp_path):
    source = {
        "LANG": "C.UTF-8",
        "JHW_RUNTIME_SESSION_BINDING": VALID_BINDING,
        "GH_PROJECT_TOKEN": "ambient-project",
        "GH_REPO_TOKEN": "ambient-repo",
        "NOTION_API_KEY": "ambient-notion",
        "JHW_RUNTIME_UNRELATED": "ambient-runtime-value",
    }
    env = launcher._board_environment(
        tmp_path,
        source,
        {"JHW_REGISTRY_DIR": "/srv/registry"},
        uid=os.getuid(),
    )

    assert env["JHW_RUNTIME_SESSION_BINDING"] == VALID_BINDING
    assert "GH_PROJECT_TOKEN" not in env
    assert "GH_REPO_TOKEN" not in env
    assert "NOTION_API_KEY" not in env
    assert "JHW_RUNTIME_UNRELATED" not in env


@pytest.mark.parametrize("_builder", ["child", "board"])
@pytest.mark.parametrize(
    "binding",
    [
        "",
        "s-" + ("a" * 31) + ":" + ("b" * 64),
        "s-" + ("A" * 32) + ":" + ("b" * 64),
        "s-" + ("a" * 32) + ":" + ("b" * 63),
        "s-" + ("a" * 32) + ":" + ("g" * 64),
        VALID_BINDING + "\n",
    ],
)
def test_invalid_runtime_session_binding_fails_closed(launcher, tmp_path, _builder, binding):
    source = {"LANG": "C.UTF-8", "JHW_RUNTIME_SESSION_BINDING": binding}

    with pytest.raises(launcher.LauncherError) as error:
        if _builder == "child":
            launcher._child_environment(
                tmp_path,
                source,
                {"JHW_REGISTRY_DIR": "/srv/registry"},
                launcher.Credentials(project="project", repository="repo", notion="notion"),
                uid=os.getuid(),
            )
        else:
            launcher._board_environment(
                tmp_path,
                source,
                {"JHW_REGISTRY_DIR": "/srv/registry"},
                uid=os.getuid(),
            )

    assert error.value.code == "RUNTIME_SESSION_BINDING_INVALID"


def test_missing_runtime_session_binding_is_not_invented(launcher, tmp_path):
    env = launcher._board_environment(
        tmp_path,
        {"LANG": "C.UTF-8"},
        {"JHW_REGISTRY_DIR": "/srv/registry"},
        uid=os.getuid(),
    )
    assert "JHW_RUNTIME_SESSION_BINDING" not in env
