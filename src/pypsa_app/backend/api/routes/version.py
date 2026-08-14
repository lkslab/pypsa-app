"""Version information endpoints"""

import pypsa
from fastapi import APIRouter

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.schemas.version import VersionResponse
from pypsa_app.backend.settings import settings

router = APIRouter()


@router.get("/", response_model=VersionResponse)
def get_version() -> VersionResponse:
    """Get PyPSA and application version information"""
    return VersionResponse(
        version=__version__,
        pypsa_version=pypsa.__version__,
        demo_mode=settings.demo_mode,
        runs_enabled=bool(settings.resolved_backends) or settings.demo_mode,
        agent_enabled=settings.agent_enabled,
    )
