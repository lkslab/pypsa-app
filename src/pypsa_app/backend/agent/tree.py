"""Loader for the instruction tree, the markdown source of every instruction.

`TREE` is the packaged tree, loaded eagerly so a malformed tree fails at import.
A file that breaks a rule raises `TreeError` naming the file and the rule.

Layout under the root: `primary.md` (required), `families/<id>.md` with an
optional `<id>.off.md`, `subagents/<name>.md`, `skills/<name>/SKILL.md` and
`fragments/<name>.md`.
"""

import string
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from pypsa_app.backend.schemas.agent import LOAD_TOOL_NAME, SKILL_NAMES

# A subagent config's request budget when its frontmatter names none.
DEFAULT_REQUEST_LIMIT = 12

CONTEXT_ROOT = Path(__file__).parent / "context"


class TreeError(Exception):
    """An instruction tree failed to load or was queried by an unknown name."""


class SubagentSpec(BaseModel, frozen=True):
    """One parsed `subagents/*.md` file."""

    name: str
    description: str
    request_limit: int = DEFAULT_REQUEST_LIMIT
    body: str


class SkillSpec(BaseModel, frozen=True):
    """One parsed `skills/<name>/SKILL.md` capability."""

    name: str
    description: str
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, str] = {}
    body: str


@dataclass(frozen=True)
class Tree:
    """The whole parsed and validated instruction tree."""

    primary: str
    families: Mapping[str, str]
    family_offs: Mapping[str, str]
    subagent_specs: Mapping[str, SubagentSpec]
    skills: tuple[SkillSpec, ...]
    fragments: Mapping[str, str]

    @property
    def family_ids(self) -> frozenset[str]:
        """The id of every family with a text."""
        return frozenset(self.families)

    @property
    def skill_names(self) -> frozenset[str]:
        """The name of every skill."""
        return frozenset(skill.name for skill in self.skills)

    @property
    def fragment_names(self) -> frozenset[str]:
        """The name of every fragment."""
        return frozenset(self.fragments)

    def family(self, id: str) -> str:  # noqa: A002 - the id is the name's whole meaning
        """The family's text. Raises `TreeError` for an unknown id."""
        text = self.families.get(id)
        if text is None:
            msg = f"no family named {id!r}"
            raise TreeError(msg)
        return text

    def family_off(self, id: str) -> str | None:  # noqa: A002 - see `family`
        """The family's off text, or `None` when it has none."""
        return self.family_offs.get(id)

    def skill(self, name: str) -> SkillSpec:
        """The named skill. Raises `TreeError` for an unknown name."""
        for spec in self.skills:
            if spec.name == name:
                return spec
        msg = f"no skill named {name!r}"
        raise TreeError(msg)

    def subagents(self) -> list[SubagentSpec]:
        """Every subagent config, in file-name order."""
        return list(self.subagent_specs.values())

    def subagent(self, name: str) -> SubagentSpec:
        """The named subagent config. Raises `TreeError` for an unknown name."""
        spec = self.subagent_specs.get(name)
        if spec is None:
            msg = f"no subagent named {name!r}"
            raise TreeError(msg)
        return spec

    def render(self, fragment: str, **values: str) -> str:
        """`fragment`'s text with `$placeholder` values substituted.

        Raises `TreeError` for an unknown fragment name or a value missing
        for one of the fragment's placeholders.
        """
        text = self.fragments.get(fragment)
        if text is None:
            msg = f"no fragment named {fragment!r}"
            raise TreeError(msg)
        try:
            return string.Template(text).substitute(**values)
        except KeyError as exc:
            msg = f"fragment {fragment!r} is missing a value for {exc}"
            raise TreeError(msg) from exc


class _RawSubagentFrontmatter(BaseModel, extra="forbid"):
    """The unvalidated shape of a `subagents/*.md` frontmatter block."""

    name: str
    description: str
    request_limit: int = DEFAULT_REQUEST_LIMIT


class _RawSkillFrontmatter(BaseModel, extra="forbid"):
    """The unvalidated shape of a `skills/<name>/SKILL.md` frontmatter block."""

    name: str
    description: str
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, str] | None = None


def _split_frontmatter(text: str, path: Path) -> tuple[dict[str, Any], str]:
    """Split `text` into its frontmatter mapping and body."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        msg = f"{path}: missing frontmatter (no opening --- line)"
        raise TreeError(msg)
    end = next(
        (i for i, line in enumerate(lines[1:], start=1) if line.strip() == "---"),
        None,
    )
    if end is None:
        msg = f"{path}: missing frontmatter (no closing --- line)"
        raise TreeError(msg)
    try:
        raw = yaml.safe_load("".join(lines[1:end]))
    except yaml.YAMLError as exc:
        msg = f"{path}: frontmatter is not valid YAML: {exc}"
        raise TreeError(msg) from exc
    if not isinstance(raw, dict):
        msg = f"{path}: frontmatter must be a YAML mapping"
        raise TreeError(msg)
    body = "".join(lines[end + 1 :]).lstrip("\n")
    return raw, body


def _load_subagent(path: Path) -> SubagentSpec:
    """Parse and validate one `subagents/*.md` file."""
    raw, body = _split_frontmatter(path.read_text(encoding="utf-8"), path)
    try:
        parsed = _RawSubagentFrontmatter.model_validate(raw)
    except ValidationError as exc:
        msg = f"{path}: invalid subagent frontmatter: {exc}"
        raise TreeError(msg) from exc
    if parsed.name != path.stem:
        msg = f"{path}: name {parsed.name!r} does not match the file name {path.stem!r}"
        raise TreeError(msg)
    return SubagentSpec(
        name=parsed.name,
        description=parsed.description,
        request_limit=parsed.request_limit,
        body=body,
    )


def _load_skill(skill_dir: Path) -> SkillSpec:
    """Parse and validate one `skills/<name>/SKILL.md` file."""
    path = skill_dir / "SKILL.md"
    raw, body = _split_frontmatter(path.read_text(encoding="utf-8"), path)
    try:
        parsed = _RawSkillFrontmatter.model_validate(raw)
    except ValidationError as exc:
        msg = f"{path}: invalid skill frontmatter: {exc}"
        raise TreeError(msg) from exc
    if parsed.name != skill_dir.name:
        msg = (
            f"{path}: name {parsed.name!r} does not match "
            f"the directory name {skill_dir.name!r}"
        )
        raise TreeError(msg)
    if parsed.name == LOAD_TOOL_NAME:
        msg = f"{path}: a skill cannot be named {LOAD_TOOL_NAME!r}"
        raise TreeError(msg)
    return SkillSpec(
        name=parsed.name,
        description=parsed.description,
        license=parsed.license,
        compatibility=parsed.compatibility,
        metadata=parsed.metadata or {},
        body=body,
    )


def _load_fragments(fragments_dir: Path) -> dict[str, str]:
    """Load every `fragments/*.md`, stripped, each a valid `string.Template`.

    Stripping lets a fragment compose into a sentence without its file's own
    trailing newline. A stray `$` raises `TreeError` naming the file.
    """
    found: dict[str, str] = {}
    if fragments_dir.is_dir():
        for path in sorted(fragments_dir.glob("*.md")):
            text = path.read_text(encoding="utf-8").strip()
            if not string.Template(text).is_valid():
                msg = f"{path}: fragment is not a valid template (a stray '$'?)"
                raise TreeError(msg)
            found[path.stem] = text
    return found


def _load_families(families_dir: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Load `families/<id>.md` texts and their optional `<id>.off.md` texts.

    An off file without its family text raises `TreeError`. A missing
    directory is an empty mapping.
    """
    families: dict[str, str] = {}
    offs: dict[str, str] = {}
    if not families_dir.is_dir():
        return families, offs
    for path in sorted(families_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8").strip()
        if path.name.endswith(".off.md"):
            offs[path.name.removesuffix(".off.md")] = text
        else:
            families[path.stem] = text
    for family_id in sorted(set(offs) - set(families)):
        msg = f"{families_dir / f'{family_id}.off.md'}: off text without {family_id}.md"
        raise TreeError(msg)
    return families, offs


def load_tree(root: Path) -> Tree:
    """Parse and validate the instruction tree rooted at `root`.

    Raises `TreeError` on the first rule the tree breaks.
    """
    primary_path = root / "primary.md"
    if not primary_path.is_file():
        msg = f"{primary_path}: missing primary.md"
        raise TreeError(msg)
    primary = primary_path.read_text(encoding="utf-8").strip()

    families, family_offs = _load_families(root / "families")

    subagents: dict[str, SubagentSpec] = {}
    subagents_dir = root / "subagents"
    if subagents_dir.is_dir():
        for path in sorted(subagents_dir.glob("*.md")):
            spec = _load_subagent(path)
            subagents[spec.name] = spec

    skills_dir = root / "skills"
    skill_dirs: list[Path] = []
    if skills_dir.is_dir():
        for skill_dir in sorted(skills_dir.iterdir()):
            if not skill_dir.is_dir():
                continue
            if not (skill_dir / "SKILL.md").is_file():
                msg = f"{skill_dir}: missing SKILL.md"
                raise TreeError(msg)
            skill_dirs.append(skill_dir)
    skills = [_load_skill(skill_dir) for skill_dir in skill_dirs]

    return Tree(
        primary=primary,
        families=MappingProxyType(families),
        family_offs=MappingProxyType(family_offs),
        subagent_specs=MappingProxyType(subagents),
        skills=tuple(skills),
        fragments=MappingProxyType(_load_fragments(root / "fragments")),
    )


TREE: Tree = load_tree(CONTEXT_ROOT)


def check_skill_names(tree: Tree) -> None:
    """Raise RuntimeError when the tree's skills differ from the contract's."""
    if tree.skill_names == SKILL_NAMES:
        return
    missing = sorted(SKILL_NAMES - tree.skill_names)
    extra = sorted(tree.skill_names - SKILL_NAMES)
    msg = (
        "the context tree's skills differ from schemas.agent.SKILL_NAMES: "
        f"missing from the tree {missing}, not in SKILL_NAMES {extra}"
    )
    raise RuntimeError(msg)


check_skill_names(TREE)
