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
