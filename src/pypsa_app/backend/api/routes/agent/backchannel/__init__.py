"""Endpoints the agent service calls with a scoped credential.

The credential embeds the turn's user, so these routes authorize as that user
without a session cookie or API key.
"""

from fastapi import APIRouter

from pypsa_app.backend.api.routes.agent.backchannel import (
    artifacts,
    backends,
    bundle,
    charts,
    configs,
    figure_bundles,
    figures,
    files,
    monitors,
    network_analysis,
    networks,
    reports,
    runs,
    statistics,
    workdir,
    workflow,
)

router = APIRouter()
router.include_router(reports.router)
router.include_router(charts.router)
router.include_router(figures.router)
router.include_router(figure_bundles.router)
router.include_router(networks.router)
router.include_router(network_analysis.router)
router.include_router(statistics.router)
router.include_router(workflow.router)
router.include_router(runs.router)
router.include_router(artifacts.router)
router.include_router(bundle.router)
router.include_router(files.router)
router.include_router(configs.router)
router.include_router(monitors.router)
router.include_router(workdir.router)
router.include_router(backends.router)

__all__ = ["router"]
