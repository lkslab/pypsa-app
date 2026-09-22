"""The curated workflow catalog, for the frontend's model dropdown"""

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.deps import get_active_user
from pypsa_app.backend.schemas.project import (
    WorkflowCatalogEntryResponse,
    WorkflowCatalogResponse,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workflow_catalog import catalog_entries

router = APIRouter()


@router.get("/", dependencies=[Depends(get_active_user)])
def list_workflows() -> WorkflowCatalogResponse:
    """The curated catalog plus the instance's default workflow."""
    return WorkflowCatalogResponse(
        entries=[
            WorkflowCatalogEntryResponse(
                model=entry.model,
                display_name=entry.display_name,
                repo_url=entry.repo_url,
                pinned_ref=entry.pinned_ref,
                private=entry.private,
            )
            for entry in catalog_entries()
        ],
        default=settings.default_workflow,
    )
