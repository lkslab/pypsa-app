"""Public (unauthenticated) API endpoints"""

from typing import Annotated

from fastapi import APIRouter, Depends
from starlette.responses import JSONResponse

from pypsa_app.backend.api.deps import require_public_run
from pypsa_app.backend.models import Run
from pypsa_app.backend.schemas.public import PublicRunResponse
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES

router = APIRouter()


@router.get("/runs/{run_id}", response_model=PublicRunResponse)
def get_public_run(run: Annotated[Run, Depends(require_public_run)]) -> JSONResponse:
    data = PublicRunResponse.model_validate(run)

    is_terminal = run.status in TERMINAL_STATUSES
    cache_control = "public, max-age=300" if is_terminal else "no-cache"

    return JSONResponse(
        content=data.model_dump(mode="json"),
        headers={"Cache-Control": cache_control},
    )
