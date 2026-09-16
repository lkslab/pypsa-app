"""The figure gallery: every chart the app can draw, for the Figures tab."""

from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.deps import get_active_user
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.agent import AgentGalleryRow
from pypsa_app.backend.services.agent.figure_gallery import gallery

router = APIRouter()


@router.get("/figures/gallery")
def get_figure_gallery(
    _user: Annotated[User, Depends(get_active_user)],
) -> list[AgentGalleryRow]:
    """One row per chart the assistant can produce, each with a few variants
    under plausible production inputs; static fixtures, the same for every user."""
    return [AgentGalleryRow(**row) for row in gallery()]
