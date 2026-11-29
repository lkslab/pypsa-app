"""The study skill's stage words map one to one onto the `Stage` literal."""

import re
from pathlib import Path
from typing import get_args

from pypsa_app.backend.schemas.study import Stage

SKILL = (
    Path(__file__).parents[3]
    / "src"
    / "pypsa_app"
    / "backend"
    / "agent"
    / "context"
    / "skills"
    / "study"
    / "SKILL.md"
)
# Words before "stage" that refer to a stage without naming one.
_REFERENCES = {"the", "current", "this", "that", "each", "every", "a", "next"}


def test_the_skill_sections_are_the_stages_in_order() -> None:
    headings = re.findall(r"^## (.+)$", SKILL.read_text(), flags=re.MULTILINE)
    slugs = tuple(heading.strip().lower().replace(" ", "-") for heading in headings)
    assert slugs == get_args(Stage)


def test_the_skill_names_no_stage_outside_the_literal() -> None:
    words = re.findall(r"\b([\w-]+) stage\b", SKILL.read_text(), flags=re.IGNORECASE)
    named = {word.lower() for word in words} - _REFERENCES
    assert named <= set(get_args(Stage))
