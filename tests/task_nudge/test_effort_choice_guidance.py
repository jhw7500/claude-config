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


def test_other_rules_keep_their_own_agent_settings_and_never_ask():
    text = " ".join(section().split())
    assert "a skill or guidance file that sets an agent's model or effort keeps it" in text
    assert "Subagents and a started unattended run do not ask" in text
