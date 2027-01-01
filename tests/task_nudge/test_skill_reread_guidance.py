"""After a compaction a session must act on the installed skill file, not on the text that comes back."""

from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
HEADING = "## Read a skill again after a compaction — 압축 뒤 스킬 다시 읽기 (전역)"


def section() -> str:
    guidance = (REPO / "claude-md/global-guidance.md").read_text(encoding="utf-8")
    assert guidance.count(HEADING) == 1
    text = guidance[guidance.index(HEADING) :]
    return " ".join(text[: text.index("\n---")].split())


def test_returned_text_is_named_as_old_even_after_an_install():
    text = section()
    assert "a skill comes back as the text this conversation loaded earlier" in text
    assert "even when the installed file has changed since" in text
    # The marks Claude Code 2.1.358 puts on the two forms of returned text.
    assert "`(Reload of …`" in text and "`(Re-invocation of …`" in text


def test_installed_file_is_read_and_followed_before_the_work_goes_on():
    text = section()
    assert "before you continue a skill's work after a compaction, read its installed file from disk and follow that text" in text


def test_every_kind_of_skill_says_where_the_installed_file_is():
    text = section()
    assert "a skill: `SKILL.md` in the folder named in its `Base directory for this skill:` line" in text
    # An update puts a plugin into a new version folder, so the folder in the old text holds the old version.
    assert "use the plugin's current folder, the `installPath` in `~/.claude/plugins/installed_plugins.json`" in text
    assert "a command: `~/.claude/commands/<name>.md`, with `:` in the name as `/` (`/jhw:task` is `jhw/task.md`)" in text
    assert "When there is no installed file, go on with the text that came back." in text


def test_read_replaces_the_skill_call_unless_the_call_has_an_effect():
    # The reminder's Skill call would bring the old text back once more.
    text = section()
    assert "This read takes the place of the Skill call that a system reminder may ask for." in text
    assert "Call the skill as well only when its frontmatter sets `effort`, `model`, `context` or `agent`" in text


def test_deep_effort_is_recognised_as_a_skill_whose_call_has_an_effect():
    _, header, _ = (REPO / "skills/deep-effort/SKILL.md").read_text(encoding="utf-8").split("---\n", 2)
    assert any(line.startswith("effort:") for line in header.splitlines())
