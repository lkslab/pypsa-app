"""Endpoints the agent service calls with a turn token.

The token embeds the turn's user, so these routes authorize as that user
without a session cookie or API key.
"""

from fastapi import APIRouter

from pypsa_app.backend.api.routes.agent.backchannel import (
    artifacts,
    bundle,
    configs,
    figure_bundles,
    figures,
    files,
    findings,
    monitors,
    network_analysis,
    networks,
    plots,
    runs,
    skills,
    subagents,
    workspace,
)

router = APIRouter()
router.include_router(findings.router)
router.include_router(figures.router)
router.include_router(figure_bundles.router)
router.include_router(networks.router)
router.include_router(network_analysis.router)
router.include_router(plots.router)
router.include_router(workspace.router)
router.include_router(runs.router)
router.include_router(artifacts.router)
router.include_router(bundle.router)
router.include_router(files.router)
router.include_router(configs.router)
router.include_router(skills.router)
router.include_router(monitors.router)
router.include_router(subagents.router)

__all__ = ["router"]
