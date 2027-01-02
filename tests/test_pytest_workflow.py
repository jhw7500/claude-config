import re
import shlex
import subprocess
from pathlib import Path, PurePosixPath

import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "pytest.yml"
DIRECT_REQUIREMENTS_PATH = ROOT / "requirements-test.in"
LOCK_PATH = ROOT / "requirements-test.lock"
RUNTIME_REQUIREMENTS_PATH = ROOT / "slack-bridge" / "requirements.txt"
SHA256_HASH_OPTION = re.compile(r"\s+--hash=sha256:([0-9a-f]{64})")
PYTEST_COMMAND = [
    "python", "-m", "pytest", "-q", "-n", "auto",
    "--deselect=tests/pre_pr_tribunal/test_evidence_runtime.py::test_generic_descendant_cannot_use_sandbox_settle_to_escape",
    "--deselect=tests/pre_pr_tribunal/test_evidence_runtime.py::test_sandbox_pid_namespace_reaps_detached_grandchild",
    *shlex.split("${{ matrix.tests }}"),
]


def _load_requirements(path):
    requirements = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.partition("#")[0].strip()
        if not line:
            continue
        requirement = Requirement(line)
        requirements[canonicalize_name(requirement.name)] = requirement
    return requirements


def _logical_requirement_lines(path):
    parts = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        continued = line.endswith("\\")
        parts.append(line[:-1].strip() if continued else line)
        if not continued:
            yield " ".join(parts)
            parts = []
    assert not parts, f"unterminated requirement in {path.name}"


def _load_hashed_lock(path):
    requirements = {}
    for line in _logical_requirement_lines(path):
        hashes = SHA256_HASH_OPTION.findall(line)
        assert hashes, f"unhashed requirement in {path.name}: {line}"
        assert len(hashes) == len(set(hashes))
        requirement_text = SHA256_HASH_OPTION.sub("", line).strip()
        assert "--hash" not in requirement_text
        requirement = Requirement(requirement_text)
        name = canonicalize_name(requirement.name)
        assert name not in requirements
        requirements[name] = requirement
    return requirements


def _exact_pin(requirement):
    specifiers = list(requirement.specifier)
    assert len(specifiers) == 1
    assert specifiers[0].operator == "=="
    assert not specifiers[0].version.endswith(".*")
    return specifiers[0].version


def _commands(step):
    return [
        shlex.split(line)
        for line in step.get("run", "").replace('\\\n', "").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _assert_unconditional_required_gate(element, label):
    assert "if" not in element, f"{label} must not have an if condition"
    continue_on_error = str(element.get("continue-on-error", "false")).lower()
    assert continue_on_error != "true", f"{label} must not continue on error"


def _load_workflow():
    return yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def _runs(arguments, path):
    ignored = [item.removeprefix("--ignore=") for item in arguments if item.startswith("--ignore=")]
    targets = [item for item in arguments if not item.startswith("--ignore=")]
    assert not any(item.startswith("-") or "::" in item for item in targets), arguments

    def under(roots):
        return any(PurePosixPath(path).is_relative_to(root) for root in roots)

    return under(targets or ["."]) and not under(ignored)


def test_pytest_workflow_runs_every_test_file_in_exactly_one_job():
    strategy = _load_workflow()["jobs"]["pytest"]["strategy"]
    assert strategy.keys() == {"fail-fast", "matrix"}
    assert strategy["fail-fast"] == "false"
    assert strategy["matrix"].keys() == {"include"}
    parts = {part["part"]: shlex.split(part["tests"]) for part in strategy["matrix"]["include"]}
    assert len(parts) == len(strategy["matrix"]["include"]) == 3

    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--", ":(glob)**/test_*.py", ":(glob)**/*_test.py"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    ).stdout.split("\0")[:-1]
    assert "tests/test_pytest_workflow.py" in tracked
    added_later = ["test_new.py", "new/test_new.py", "tests/test_new.py", "tests/pre_pr_tribunal/test_new.py"]
    jobs = {path: [name for name, arguments in parts.items() if _runs(arguments, path)] for path in tracked + added_later}
    assert {path: names for path, names in jobs.items() if len(names) != 1} == {}
    assert {names[0] for names in jobs.values()} == set(parts)


def test_pytest_workflow_pins_ubuntu_22_for_bubblewrap_user_namespaces():
    workflow = _load_workflow()

    assert workflow["jobs"]["pytest"]["runs-on"] == "ubuntu-22.04"


def test_pytest_workflow_installs_bubblewrap_before_running_tests():
    workflow = _load_workflow()
    steps = workflow["jobs"]["pytest"]["steps"]
    pytest_step_index = next(
        index
        for index, step in enumerate(steps)
        if PYTEST_COMMAND in _commands(step)
    )
    installers = [
        (index, step, command)
        for index, step in enumerate(steps)
        for command in _commands(step)
        if command[:3] == ["sudo", "apt-get", "install"]
        and "bubblewrap" in command
    ]

    assert len(installers) == 1
    install_index, install_step, install_command = installers[0]
    assert install_index < pytest_step_index
    _assert_unconditional_required_gate(install_step, "bubblewrap install step")
    assert "--yes" in install_command or "-y" in install_command


def test_pytest_workflow_clears_loader_and_pytest_environment_options():
    workflow = _load_workflow()
    steps = workflow["jobs"]["pytest"]["steps"]
    test_steps = [
        step
        for step in steps
        if PYTEST_COMMAND in _commands(step)
    ]

    assert len(test_steps) == 1
    assert _commands(test_steps[0]) == [
        ["unset", "LD_LIBRARY_PATH", "PYTEST_ADDOPTS"],
        PYTEST_COMMAND,
    ]


def test_required_pytest_workflow_deselects_only_two_process_cleanup_cases():
    assert WORKFLOW_PATH.is_file(), "the repository has no pytest workflow"
    assert LOCK_PATH.is_file(), "the repository has no hashed pytest lock"
    assert DIRECT_REQUIREMENTS_PATH.is_file(), "the direct pytest inputs are missing"
    workflow = _load_workflow()

    assert workflow["name"] == "Pytest"
    triggers = workflow["on"]
    assert triggers["push"]["branches"] == ["master"]
    assert "pull_request" in triggers
    pull_request = triggers["pull_request"]
    assert pull_request == "" or pull_request == {}
    assert "paths" not in triggers["push"]
    assert "paths-ignore" not in triggers["push"]

    pytest_job = workflow["jobs"]["pytest"]
    assert pytest_job["name"] == "Pytest (${{ matrix.part }})"
    _assert_unconditional_required_gate(pytest_job, "pytest job")
    steps = pytest_job["steps"]

    setup_python_steps = [
        step for step in steps if step.get("uses", "").startswith("actions/setup-python@")
    ]
    assert len(setup_python_steps) == 1
    assert setup_python_steps[0]["with"]["python-version"] == "3.10"

    step_commands = [
        (step, command)
        for step in steps
        for command in _commands(step)
    ]
    install_steps = [
        (step, command)
        for step, command in step_commands
        if command[:4] == ["python", "-m", "pip", "install"]
    ]
    assert len(install_steps) == 1
    install_step, install_command = install_steps[0]
    _assert_unconditional_required_gate(install_step, "dependency install step")
    assert "--require-hashes" in install_command
    requirement_files = [
        install_command[index + 1]
        for index, token in enumerate(install_command[:-1])
        if token in {"-r", "--requirement"}
    ]
    assert requirement_files == ["requirements-test.lock"]

    test_steps = [
        (step, command)
        for step, command in step_commands
        if command[:3] == ["python", "-m", "pytest"]
    ]
    assert len(test_steps) == 1
    test_step, test_command = test_steps[0]
    _assert_unconditional_required_gate(test_step, "pytest step")
    for scope in (workflow, pytest_job, test_step):
        assert "PYTEST_ADDOPTS" not in scope.get("env", {})
    assert test_command == PYTEST_COMMAND

    direct_requirements = _load_requirements(DIRECT_REQUIREMENTS_PATH)
    runtime_requirements = _load_requirements(RUNTIME_REQUIREMENTS_PATH)
    required_names = {"packaging", "pytest", "pytest-xdist", "pyyaml", *runtime_requirements}
    assert direct_requirements.keys() == required_names
    for requirement in direct_requirements.values():
        _exact_pin(requirement)
    for name, runtime_requirement in runtime_requirements.items():
        pinned_version = _exact_pin(direct_requirements[name])
        assert runtime_requirement.specifier.contains(pinned_version)

    locked_requirements = _load_hashed_lock(LOCK_PATH)
    expected_lock_names = {
        "exceptiongroup",
        "execnet",
        "iniconfig",
        "packaging",
        "pluggy",
        "pygments",
        "pytest",
        "pytest-xdist",
        "pyyaml",
        "slack-bolt",
        "slack-sdk",
        "tomli",
        "typing-extensions",
    }
    assert locked_requirements.keys() == expected_lock_names
    for name, requirement in locked_requirements.items():
        locked_version = _exact_pin(requirement)
        if name in direct_requirements:
            assert locked_version == _exact_pin(direct_requirements[name])
