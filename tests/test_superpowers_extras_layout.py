"""The extras skill loads one skill's rules at a time; every rule file must stay reachable."""

from pathlib import Path
import re


SKILL_DIR = Path(__file__).parents[1] / "skills/superpowers-extras"


def skill_text():
    return (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")


def named_skills():
    # The description decides when the skill loads, so it is the list the files must match.
    description = re.search(r"(?m)^description: (.*)$", skill_text()).group(1)
    listed = re.search(r"process skill — (.*?)\. ", description).group(1)
    return [name.strip() for name in listed.split(",")]


def linked_files():
    return re.findall(
        r"(?m)^\| `superpowers:([a-z-]+)` \| \[references/([a-z-]+)\.md\]\(references/([a-z-]+)\.md\) \|$",
        skill_text(),
    )


def test_every_named_skill_links_to_its_own_file():
    names = named_skills()
    assert len(names) == len(set(names)) == 10
    assert linked_files() == [(name, name, name) for name in names]


def test_the_rule_files_are_exactly_the_named_skills():
    files = {path.stem: path for path in (SKILL_DIR / "references").glob("*")}
    assert set(files) == set(named_skills())
    for name, path in files.items():
        text = path.read_text(encoding="utf-8")
        assert re.findall(r"(?m)^## superpowers:.*$", text) == [f"## superpowers:{name}"], name
        assert re.search(r"(?m)^### (?:⚠ Amends|Adds)\b", text), name


def test_the_loaded_page_holds_no_rules():
    # Break: a rule added to SKILL.md is read with every skill again, the cost the split removed.
    assert re.findall(r"(?m)^(?:## superpowers:|### ).*$", skill_text()) == []


def test_the_page_names_the_files_that_apply_without_their_skill():
    # Break: readers leave a file unread when they did not load its skill, unless the page names it.
    page = " ".join(skill_text().split())
    assert "Before you claim that work is complete, fixed or passing, read the verification-before-completion file" in page
    assert "before you dispatch any agent, the dispatching-parallel-agents file" in page


def test_a_rule_quoted_as_above_or_below_is_in_the_same_file():
    # Break: a rule moved to another file leaves its readers a pointer to text they never see.
    pointers = 0
    for path in sorted((SKILL_DIR / "references").glob("*.md")):
        text = " ".join(path.read_text(encoding="utf-8").split())
        for name in re.findall(r'"([^"]+)" (?:above|below)\b', text):
            pointers += 1
            assert text.count(name) > 1, (path.name, name)
    assert pointers
