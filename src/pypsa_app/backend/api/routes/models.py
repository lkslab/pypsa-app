"""The model registry: the registered models and their card metadata."""

from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.deps import get_active_user
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.models import ModelListResponse, ModelSummary
from pypsa_app.backend.services.models import model_listing, model_summary

router = APIRouter()


@router.get("/")
def list_models(
    _user: Annotated[User, Depends(get_active_user)],
) -> ModelListResponse:
    """Every registered model with its card and derived counts."""
    return model_listing()


@router.get("/{model_id}")
def get_model(
    model_id: str,
    _user: Annotated[User, Depends(get_active_user)],
) -> ModelSummary:
    """One registered model; 404 listing the known ids for an unknown one."""
    return model_summary(model_id)
