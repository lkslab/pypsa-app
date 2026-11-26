"""The capability sheet: what the app can do, as the review's ground truth
for an `app` interview (and context for every other kind).

Hand-written facts (`app_facts.md`) first, the landing tiles the frontend
offers (with the sentence each seeds), then what a live instance reports:
the tools and nested agents the assistant sees from a fresh session, read
through the session's own Context-tab routes. No model call is involved.
"""

from __future__ import annotations

import re
from importlib import resources
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path
    from uuid import UUID

    from testbench.client import AppClient

# One tile entry of the frontend registry: id, label, icon, then the seed
# sentence the tile puts in the composer.
_TILE_RE = re.compile(
    r'id:\s*"?([A-Za-z_-]+)"?,\s*label:\s*"([^"]+)",\s*icon:\s*\w+,\s*seed:\s*"([^"]+)"'
)
_TILES_FILE = "frontend/app/src/features/assistant/study-types.ts"


def packaged_facts() -> str:
    return resources.files("testbench.evals").joinpath("app_facts.md").read_text()


def tiles_from_repo(app_repo: Path) -> list[tuple[str, str, str]]:
    """The landing tiles (id, label, seed sentence) the frontend's registry
    lists; the playground's id is a constant there, read as `playground`."""
    path = app_repo / _TILES_FILE
    if not path.is_file():
        return []
    return [
        ("playground" if tile_id == "PLAYGROUND" else tile_id, label, seed)
        for tile_id, label, seed in _TILE_RE.findall(path.read_text())
    ]


def tile_seeds(app_repo: Path) -> dict[str, str]:
    """Tile id to the sentence it seeds, for a seeded persona's opener."""
    return {tile_id: seed for tile_id, _label, seed in tiles_from_repo(app_repo)}


def _first_sentence(text: str) -> str:
    text = " ".join(text.split())
    for end in (". ", "\n"):
        if end in text:
            return text.split(end, 1)[0] + "."
    return text


def _name_of(row: dict[str, Any]) -> str:
    return str(row.get("name") or row.get("id") or "")


async def live_capabilities(
    client: AppClient, project_id: UUID
) -> tuple[dict[str, str], dict[str, str]]:
    """Tools and nested agents by name, read from one throwaway session in
    `project_id`: every chat starts with the same toolset, the skills the
    assistant loads widen it later."""
    tools: dict[str, str] = {}
    agents: dict[str, str] = {}
    row = await client.create_session(project_id, "capability probe")
    session_id = row["id"]
    for tool in await client.tools(session_id):
        name = _name_of(tool)
        if name and name not in tools:
            tools[name] = _first_sentence(str(tool.get("description", "")))
    for agent in await client.subagents(session_id):
        name = _name_of(agent)
        if name and name not in agents:
            agents[name] = _first_sentence(str(agent.get("description", "")))
    return tools, agents


def render_sheet(
    facts: str,
    tiles: list[tuple[str, str, str]],
    tools: dict[str, str],
    agents: dict[str, str],
) -> str:
    parts = [facts.strip()]
    if tiles:
        parts.append(
            "## Landing tiles (each seeds a sentence into the composer; "
            "the assistant scopes from the words)\n"
            + "\n".join(
                f"- `{tile_id}`: {label} — “{seed}”" for tile_id, label, seed in tiles
            )
        )
    if tools:
        parts.append(
            "## Assistant tools (what it can do in a chat, by tool name)\n"
            + "\n".join(f"- `{name}`: {desc}" for name, desc in sorted(tools.items()))
        )
    if agents:
        parts.append(
            "## Nested agents it dispatches\n"
            + "\n".join(f"- `{name}`: {desc}" for name, desc in sorted(agents.items()))
        )
    return "\n\n".join(parts) + "\n"


async def build_capability_sheet(
    client: AppClient, project_id: UUID, app_repo: Path
) -> str:
    """The whole sheet for the instance `client` talks to."""
    tools, agents = await live_capabilities(client, project_id)
    return render_sheet(packaged_facts(), tiles_from_repo(app_repo), tools, agents)
