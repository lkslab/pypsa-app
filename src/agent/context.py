"""Loader for the assistant's context tree, the markdown source of every
instruction the model reads.

The tree lives under `src/agent/context/`, shipped as package data. It has a root
`SYSTEM.md`, agent configs under `agents/*.md` (each frontmatter plus body),
skill capabilities under `skills/<name>/SKILL.md`, and composable text
fragments under `fragments/*.md`. `load_tree` parses and validates a tree
directory into a `ContextTree`. `TREE` is the packaged tree, loaded eagerly
so a malformed tree fails at import time rather than at first use. Tests
point `load_tree` at fixture trees instead, so the validation rules below
are exercised without touching the packaged content.

The tree holds exactly one primary agent. A skill is loaded mid-turn through
the `load_skill` tool (`agent.skill_tools`), which widens the toolsets named by
the skill's `allowed-tools` and adds its body to the instructions. The packaged
tree ships two: `study` and `playground`.

Frontmatter is the YAML block between a file's first two `---` lines,
validated against a strict (`extra="forbid"`) schema before anything else
runs. A file that fails validation raises `ContextError` naming the file and
the rule it broke.

A `mode: nested` entry is one of the assistant's own nested agents
(`agent.subagent.run_nested`: the scoper, the runner, the analysts, ...):
its body is the instructions and its `request_limit` the cap its module
runs it under, while the typed input and output, its tools and the tool
that dispatches it stay in code. `ContextTree.nested` looks one up.

A `mode: subagent` entry is a `delegate` subagent (`agent.subagents`), looked
up with `ContextTree.subagent`.
"""

import string
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, ValidationError

from agent_contract.skills import LOAD_TOOL_NAME, SKILL_NAMES

# A subagent config's request budget when its frontmatter names none.
DEFAULT_REQUEST_LIMIT = 12

CONTEXT_ROOT = Path(__file__).parent / "context"

TOOLSET_NAMES: frozenset[str] = frozenset(
    {
        "core",
        "scope",
        "run",
        "analyse",
        "network",
        "chart",
        "artifact",
        "bundle",
        "runner",
        "check",
        "project",
        "runs",
        "toy",
        "study",
    }
)

# Fragment name -> the set of $placeholders it may use. string.Template's
# own identifier syntax, checked with get_identifiers().
FRAGMENTS: dict[str, frozenset[str]] = {
    "chart-guide": frozenset(),
    "project": frozenset({"root", "checkout", "clause"}),
    "checkout": frozenset({"workflow", "model"}),
    "unprofiled": frozenset({"model"}),
    "checkout-cloning": frozenset(),
    "checkout-failed": frozenset(),
    "no-checkout": frozenset(),
    "workflow-cloning": frozenset(),
    "workflow-failed": frozenset({"error"}),
    "workflow-absent": frozenset(),
    "study-manner": frozenset(),
    "study-core": frozenset(),
    "stage-scoping": frozenset(),
    "stage-pre-bundle": frozenset(),
    "stage-post-oracle": frozenset(),
    "chat": frozenset(),
    "landing-heading": frozenset(),
    "state-study": frozenset({"runs"}),
    "state-own": frozenset(),
    "state-empty": frozenset(),
    "tile-head": frozenset({"title", "brief"}),
    "tile-topic": frozenset({"topic"}),
    "tile-import": frozenset(),
    "tile-playground": frozenset(),
    "toy-index-heading": frozenset({"directory"}),
    "armed-monitors": frozenset(),
    "since-last-turn": frozenset(),
    "halt": frozenset({"reason"}),
    "skill-catalog": frozenset(),
    "title": frozenset(),
    "project-title": frozenset(),
    "compaction": frozenset(),
    "compacted-history": frozenset({"summary"}),
    "decision-emulation": frozenset(),
    "backends": frozenset({"fallback", "list"}),
    "backends-default": frozenset({"name"}),
    "backends-no-default": frozenset(),
}


class ContextError(Exception):
    """A context tree failed to load. The message names the file and rule."""


class AgentSpec(BaseModel, frozen=True):
    """One parsed `agents/*.md` file: a primary agent, a subagent config or
    a nested agent."""

    name: str
    description: str
    mode: Literal["primary", "subagent", "nested"]
    tools: tuple[str, ...] = ()
    default: bool = False
    request_limit: int = DEFAULT_REQUEST_LIMIT
    body: str


class SkillSpec(BaseModel, frozen=True):
    """One parsed `skills/<name>/SKILL.md` capability.

    `allowed_tools` names the toolsets the skill brings: they show once it is
    loaded (`agent.skill_tools.toolsets_in_effect`).
    """

    name: str
    description: str
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, str] = {}
    allowed_tools: tuple[str, ...] = ()
    body: str


@dataclass(frozen=True)
class ContextTree:
    """The whole parsed and validated context tree."""

    system: str
    agents: Mapping[str, AgentSpec]
    default: AgentSpec
    skills: tuple[SkillSpec, ...]
    fragments: Mapping[str, str]

    @property
    def skill_names(self) -> frozenset[str]:
        """The name of every skill."""
        return frozenset(skill.name for skill in self.skills)

    def skill(self, name: str) -> SkillSpec:
        """The named skill. Raises `ContextError` for an unknown name."""
        for spec in self.skills:
            if spec.name == name:
                return spec
        msg = f"no skill named {name!r}"
        raise ContextError(msg)

    def subagents(self) -> list[AgentSpec]:
        """Every subagent config, in file-name order."""
        return [spec for spec in self.agents.values() if spec.mode == "subagent"]

    def nested(self, name: str) -> AgentSpec:
        """The named nested agent. Raises `ContextError` for an unknown name
        or one naming another mode."""
        spec = self.agents.get(name)
        if spec is None or spec.mode != "nested":
            msg = f"no nested agent named {name!r}"
            raise ContextError(msg)
        return spec

    def nested_agents(self) -> list[AgentSpec]:
        """Every nested agent, in file-name order."""
        return [spec for spec in self.agents.values() if spec.mode == "nested"]

    def subagent(self, name: str) -> AgentSpec:
        """The named subagent config.

        Raises `ContextError` for an unknown name or one naming a primary.
        """
        spec = self.agents.get(name)
        if spec is None or spec.mode != "subagent":
            msg = f"no subagent named {name!r}"
            raise ContextError(msg)
        return spec

    def prompt(self, agent: AgentSpec) -> str:
        """The full instruction text for the primary `agent`.

        The root system prose plus its own body, joined by a single blank
        line. An empty body (a legitimate primary shape, whose whole prose lives
        in SYSTEM.md) collapses to the system prose alone, no dangling join.

        A nested agent's prompt is its body alone. Raises `ContextError` for a
        subagent, which never carries the root.
        """
        if agent.mode == "nested":
            return agent.body
        if agent.mode != "primary":
            msg = f"{agent.name!r} is not a primary agent"
            raise ContextError(msg)
        if not agent.body:
            return self.system
        return f"{self.system}\n{agent.body}"

    def render(self, fragment: str, **values: str) -> str:
        """`fragment`'s text with `$placeholder` values substituted.

        Raises `ContextError` for an unknown fragment name or a value missing
        for one of the fragment's placeholders.
        """
        text = self.fragments.get(fragment)
        if text is None:
            msg = f"no fragment named {fragment!r}"
            raise ContextError(msg)
        try:
            return string.Template(text).substitute(**values)
        except KeyError as exc:
            msg = f"fragment {fragment!r} is missing a value for {exc}"
            raise ContextError(msg) from exc


class _RawAgentFrontmatter(BaseModel, extra="forbid"):
    """The unvalidated shape of an `agents/*.md` frontmatter block."""

    name: str
    description: str
    mode: Literal["primary", "subagent", "nested"]
    tools: list[str] | None = None
    default: bool | None = None
    request_limit: int | None = None


class _RawSkillFrontmatter(BaseModel, extra="forbid", populate_by_name=True):
    """The unvalidated shape of a `skills/<name>/SKILL.md` frontmatter block."""

    name: str
    description: str
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, str] | None = None
    allowed_tools: list[str] | None = Field(default=None, alias="allowed-tools")


def _split_frontmatter(text: str, path: Path) -> tuple[dict[str, Any], str]:
    """Split `text` into its frontmatter mapping and body.

    Frontmatter is the block between the first two `---` lines. The body is
    everything after the closing `---`, stripped of leading blank lines.
    """
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        msg = f"{path}: missing frontmatter (no opening --- line)"
        raise ContextError(msg)
    end = next(
        (i for i, line in enumerate(lines[1:], start=1) if line.strip() == "---"),
        None,
    )
    if end is None:
        msg = f"{path}: missing frontmatter (no closing --- line)"
        raise ContextError(msg)
    try:
        raw = yaml.safe_load("".join(lines[1:end]))
    except yaml.YAMLError as exc:
        msg = f"{path}: frontmatter is not valid YAML: {exc}"
        raise ContextError(msg) from exc
    if not isinstance(raw, dict):
        msg = f"{path}: frontmatter must be a YAML mapping"
        raise ContextError(msg)
    body = "".join(lines[end + 1 :]).lstrip("\n")
    return raw, body


def _load_agent(path: Path) -> AgentSpec:
    """Parse and validate one `agents/*.md` file."""
    raw, body = _split_frontmatter(path.read_text(encoding="utf-8"), path)
    try:
        parsed = _RawAgentFrontmatter.model_validate(raw)
    except ValidationError as exc:
        msg = f"{path}: invalid agent frontmatter: {exc}"
        raise ContextError(msg) from exc
    if parsed.name != path.stem:
        msg = f"{path}: name {parsed.name!r} does not match the file name {path.stem!r}"
        raise ContextError(msg)
    if parsed.mode == "primary":
        if parsed.request_limit is not None:
            msg = f"{path}: a primary agent cannot carry request_limit"
            raise ContextError(msg)
        tools = tuple(parsed.tools or [])
        for tool_name in tools:
            if tool_name not in TOOLSET_NAMES:
                msg = f"{path}: unknown toolset {tool_name!r}"
                raise ContextError(msg)
        return AgentSpec(
            name=parsed.name,
            description=parsed.description,
            mode="primary",
            tools=tools,
            default=bool(parsed.default),
            body=body,
        )
    if parsed.tools is not None:
        msg = f"{path}: a {parsed.mode} agent cannot carry tools"
        raise ContextError(msg)
    if parsed.default is not None:
        msg = f"{path}: a {parsed.mode} agent cannot carry default"
        raise ContextError(msg)
    if parsed.mode == "nested":
        return AgentSpec(
            name=parsed.name,
            description=parsed.description,
            mode="nested",
            request_limit=parsed.request_limit or DEFAULT_REQUEST_LIMIT,
            body=body,
        )
    request_limit = parsed.request_limit
    if request_limit is None:
        request_limit = DEFAULT_REQUEST_LIMIT
    return AgentSpec(
        name=parsed.name,
        description=parsed.description,
        mode="subagent",
        request_limit=request_limit,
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
        raise ContextError(msg) from exc
    if parsed.name != skill_dir.name:
        msg = (
            f"{path}: name {parsed.name!r} does not match "
            f"the directory name {skill_dir.name!r}"
        )
        raise ContextError(msg)
    if parsed.name == LOAD_TOOL_NAME:
        msg = f"{path}: a skill cannot be named {LOAD_TOOL_NAME!r}"
        raise ContextError(msg)
    allowed_tools = tuple(parsed.allowed_tools or [])
    for tool_name in allowed_tools:
        if tool_name not in TOOLSET_NAMES:
            msg = f"{path}: unknown toolset {tool_name!r}"
            raise ContextError(msg)
    return SkillSpec(
        name=parsed.name,
        description=parsed.description,
        license=parsed.license,
        compatibility=parsed.compatibility,
        metadata=parsed.metadata or {},
        allowed_tools=allowed_tools,
        body=body,
    )


def _load_fragments(fragments_dir: Path) -> dict[str, str]:
    """Load and validate every fragment named in `FRAGMENTS`.

    A file whose stem is not in `FRAGMENTS` raises `ContextError`, as does a
    name in `FRAGMENTS` missing its file. Text is stripped of leading and
    trailing whitespace at load, so a fragment composes into a sentence
    without carrying its file's own trailing newline. Its text must form a
    valid `string.Template` (no stray `$`), and its `$placeholders` must be a
    subset of the names allowed for it.
    """
    found: dict[str, str] = {}
    if fragments_dir.is_dir():
        for path in sorted(fragments_dir.glob("*.md")):
            if path.stem not in FRAGMENTS:
                msg = f"{path}: not a known fragment name"
                raise ContextError(msg)
            found[path.stem] = path.read_text(encoding="utf-8").strip()
    missing = sorted(set(FRAGMENTS) - set(found))
    if missing:
        msg = f"{fragments_dir}: missing fragment(s): {missing}"
        raise ContextError(msg)
    for name, text in found.items():
        allowed = FRAGMENTS[name]
        path = fragments_dir / f"{name}.md"
        template = string.Template(text)
        if not template.is_valid():
            msg = f"{path}: fragment is not a valid template (a stray '$'?)"
            raise ContextError(msg)
        placeholders = set(template.get_identifiers())
        if not placeholders <= allowed:
            extra = sorted(placeholders - allowed)
            msg = (
                f"{path}: fragment carries placeholder(s) outside "
                f"{sorted(allowed)}: {extra}"
            )
            raise ContextError(msg)
    return found


def load_tree(root: Path) -> ContextTree:
    """Parse and validate the context tree rooted at `root`.

    Raises `ContextError` on the first rule the tree breaks. See this
    module's docstring and the individual helpers for the rules checked.
    """
    system_path = root / "SYSTEM.md"
    if not system_path.is_file():
        msg = f"{system_path}: missing SYSTEM.md"
        raise ContextError(msg)
    system = system_path.read_text(encoding="utf-8")

    agents: dict[str, AgentSpec] = {}
    agents_dir = root / "agents"
    if agents_dir.is_dir():
        for path in sorted(agents_dir.glob("*.md")):
            spec = _load_agent(path)
            agents[spec.name] = spec

    defaults = [
        spec for spec in agents.values() if spec.mode == "primary" and spec.default
    ]
    if len(defaults) != 1:
        msg = (
            f"{agents_dir}: expected exactly one default primary agent, "
            f"found {len(defaults)}"
        )
        raise ContextError(msg)
    default = defaults[0]
    primaries = [spec for spec in agents.values() if spec.mode == "primary"]
    if len(primaries) != 1:
        msg = (
            f"{agents_dir}: expected exactly one primary agent, found {len(primaries)}"
        )
        raise ContextError(msg)

    skills_dir = root / "skills"
    skill_dirs: list[Path] = []
    if skills_dir.is_dir():
        for skill_dir in sorted(skills_dir.iterdir()):
            if not skill_dir.is_dir():
                continue
            if not (skill_dir / "SKILL.md").is_file():
                msg = f"{skill_dir}: missing SKILL.md"
                raise ContextError(msg)
            skill_dirs.append(skill_dir)
    skills = [_load_skill(skill_dir) for skill_dir in skill_dirs]

    fragments = _load_fragments(root / "fragments")

    return ContextTree(
        system=system,
        agents=MappingProxyType(agents),
        default=default,
        skills=tuple(skills),
        fragments=MappingProxyType(fragments),
    )


TREE: ContextTree = load_tree(CONTEXT_ROOT)


def check_skill_names(tree: ContextTree) -> None:
    """Raise RuntimeError when the tree's skills differ from the contract's."""
    if tree.skill_names == SKILL_NAMES:
        return
    missing = sorted(SKILL_NAMES - tree.skill_names)
    extra = sorted(tree.skill_names - SKILL_NAMES)
    msg = (
        "the context tree's skills differ from agent_contract.skills.SKILL_NAMES: "
        f"missing from the tree {missing}, not in SKILL_NAMES {extra}"
    )
    raise RuntimeError(msg)


check_skill_names(TREE)
