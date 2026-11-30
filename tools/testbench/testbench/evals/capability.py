"""The capability sheet: what the app can do, as the review's ground truth
for an `app` interview (and context for every other kind).

Hand-written facts (`app_facts.md`) first, then the topic tiles a live
instance offers the project (`GET agent/topics`). No model call is involved.
"""

from __future__ import annotations

import re
from importlib import resources
from typing import TYPE_CHECKING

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


async def build_capability_sheet(client: AppClient, project_id: UUID) -> str:
    """The facts, then the topic tiles the instance offers `project_id`."""
    tiles = await client.topics(project_id)
    parts = [packaged_facts().strip()]
    if tiles:
        parts.append(
            "## Topic tiles (each seeds a question into the composer; "
            "the assistant scopes from the words)\n"
            + "\n".join(
                f"- `{tile['id']}`: {tile['title']} — “{tile['question']}”"
                for tile in tiles
            )
        )
    return "\n\n".join(parts) + "\n"
