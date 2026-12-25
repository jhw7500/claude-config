"""The effort question in the global guidance and the deep-effort skill must promise the same level."""

from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
HEADING = "## Model and effort choice — 모델·작업 강도 선택 (전역)"


def section() -> str:
    guidance = (REPO / "claude-md/global-guidance.md").read_text(encoding="utf-8")
    assert guidance.count(HEADING) == 1
    text = guidance[guidance.index(HEADING) :]
    return text[: text.index("\n---")]


def frontmatter() -> dict[str, str]:
    skill = (REPO / "skills/deep-effort/SKILL.md").read_text(encoding="utf-8")
    _, header, _ = skill.split("---\n", 2)
    return dict(line.split(": ", 1) for line in header.splitlines())


def test_offered_level_is_the_level_the_skill_sets():
    header = frontmatter()
    assert header["name"] == "deep-effort"
    assert header["effort"] == "xhigh"
    assert "`깊게`: `xhigh` effort for this task" in section()
    assert "invoke the `deep-effort` skill" in section()


def test_claude_can_invoke_the_skill_and_it_names_no_model():
    # `model` applies only when the user types the skill's name, so the guidance must not rely on it.
    assert set(frontmatter()) == {"name", "description", "effort"}


def test_level_is_read_before_every_invocation():
    # The skill's own level applies as soon as it is invoked, so its body is too late to protect a `max` session.
    assert "`printenv CLAUDE_EFFORT` before you ask and before each time you invoke `deep-effort`" in section()
    assert "Run `printenv CLAUDE_EFFORT` first" in frontmatter()["description"]


def test_nothing_changes_until_the_user_sets_a_mode():
    text = section()
    assert "run `printenv EFFORT_CHOICE CLAUDE_EFFORT`" in text
    modes = [line for line in text.splitlines() if line.startswith("- ") and "`: " in line[:40]]
    assert [line.split(": ", 1)[0] for line in modes] == ["- no mode, or `fixed`", "- `ask`", "- `auto`"]
    assert "Neither ask nor mention model or effort" in modes[0]
    assert "`AskUserQuestion`" in modes[1]
    assert "without asking" in modes[2]


def test_readme_shows_how_to_start_each_mode():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    for command in ("EFFORT_CHOICE=ask claude --effort medium", "EFFORT_CHOICE=auto claude --effort medium"):
        assert command in readme


def test_other_rules_keep_their_own_agent_settings_and_never_ask():
    text = " ".join(section().split())
    assert "a skill or guidance file that sets an agent's model or effort keeps it" in text
    assert "Subagents and a started unattended run do not ask" in text
