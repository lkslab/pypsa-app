"""The assistant agent and its tools. Tools call the pypsa-app API only."""

from dataclasses import dataclass
from typing import Any

import httpx
from pydantic_ai import Agent, RunContext

INSTRUCTIONS = """\
You are the PyPSA App assistant. You help users understand their energy system
networks and write reports about them.

You can list the user's networks and save markdown reports into the app.
Reports use `## ` headings for sections. Do not include a `# ` title line,
the report name is passed separately. When the user asks for a report or a
written summary, save it with save_report and tell them where to find it.
Keep chat answers concise.
"""


@dataclass
class TurnDeps:
    app_base_url: str
    turn_token: str
    http: httpx.AsyncClient


def _headers(deps: TurnDeps) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {deps.turn_token}",
        "Accept": "application/json",
    }


agent: Agent[TurnDeps, str] = Agent(deps_type=TurnDeps, instructions=INSTRUCTIONS)


@agent.tool
async def list_networks(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List the user's energy system networks with their ids and names."""
    response = await ctx.deps.http.get(
        f"{ctx.deps.app_base_url}/api/v1/agent/networks", headers=_headers(ctx.deps)
    )
    response.raise_for_status()
    return response.json()


@agent.tool
async def save_report(
    ctx: RunContext[TurnDeps], name: str, markdown: str
) -> dict[str, Any]:
    """Save a markdown report into the app. Returns the created report reference."""
    response = await ctx.deps.http.post(
        f"{ctx.deps.app_base_url}/api/v1/agent/reports",
        headers=_headers(ctx.deps),
        json={"name": name, "markdown": markdown},
    )
    response.raise_for_status()
    return response.json()
