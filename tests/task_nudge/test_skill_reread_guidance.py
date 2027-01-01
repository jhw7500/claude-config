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


def test_both_kinds_of_skill_say_where_the_installed_file_is():
    text = section()
    assert "a skill: `SKILL.md` in the folder named in its `Base directory for this skill:` line" in text
    assert "a `/jhw:*` command: `~/.claude/commands/jhw/<name>.md`" in text


def test_read_replaces_the_skill_call_a_reminder_asks_for():
    # The reminder's Skill call would bring the old text back once more.
    assert "This read takes the place of the Skill call that a system reminder may ask for." in section()
