"""The model registry as the API serves it."""

from knowledge import KnowledgeError, Registry
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.schemas.models import ModelListResponse, ModelSummary
from pypsa_app.backend.settings import settings


def model_listing(registry: Registry | None = None) -> ModelListResponse:
    """Every model in `registry` (default: the configured one) and the id a project
    created without one falls back to."""
    entries = (registry or Registry.open(settings.knowledge_path)).models()
    return ModelListResponse(
        default_model=settings.default_model,
        models=[ModelSummary.from_entry(entry) for entry in entries],
    )


def model_summary(model_id: str) -> ModelSummary:
    """One model; a `NotFoundError` listing the known ids for an unknown one."""
    registry = Registry.open(settings.knowledge_path)
    try:
        registry.manifest(model_id)
    except KnowledgeError as exc:
        raise NotFoundError(str(exc)) from exc
    entry = next(e for e in registry.models() if e.manifest.id == model_id)
    return ModelSummary.from_entry(entry)
