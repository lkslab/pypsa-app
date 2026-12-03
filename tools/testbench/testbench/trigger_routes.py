"""Routes for triggers, batches and settings."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, Response

from testbench.batches import BatchRow  # noqa: TC001 - FastAPI reads annotations
from testbench.cron import next_fire, parse_cron
from testbench.triggers import (
    Settings,
    SettingsOut,
    Trigger,
    TriggerIn,
    price_roles,
)

_NOT_FOUND = 404
_CONFLICT = 409
_UNPROCESSABLE = 422

router = APIRouter()


def _validate(data: TriggerIn) -> None:
    if data.kind != "schedule":
        return
    try:
        next_fire(parse_cron(data.schedule or ""), datetime.now(UTC))
    except ValueError as exc:
        raise HTTPException(_UNPROCESSABLE, f"bad cron: {exc}") from exc


def _trigger(request: Request, trigger_id: int) -> Trigger:
    found = request.app.state.triggers.get(trigger_id)
    if found is None:
        raise HTTPException(_NOT_FOUND, "unknown trigger")
    return found  # type: ignore[no-any-return]


@router.get("/api/triggers")
async def list_triggers(request: Request) -> list[Trigger]:
    request.app.state.triggers.seed_defaults()
    return request.app.state.triggers.list()  # type: ignore[no-any-return]


@router.post("/api/triggers", status_code=201)
async def create_trigger(request: Request, data: TriggerIn) -> Trigger:
    _validate(data)
    return request.app.state.triggers.create(data)  # type: ignore[no-any-return]


@router.put("/api/triggers/{trigger_id}")
async def update_trigger(request: Request, trigger_id: int, data: TriggerIn) -> Trigger:
    _validate(data)
    updated = request.app.state.triggers.update(trigger_id, data)
    if updated is None:
        raise HTTPException(_NOT_FOUND, "unknown trigger")
    return updated  # type: ignore[no-any-return]


@router.delete("/api/triggers/{trigger_id}", status_code=204)
async def delete_trigger(request: Request, trigger_id: int) -> Response:
    if not request.app.state.triggers.delete(trigger_id):
        raise HTTPException(_NOT_FOUND, "unknown trigger")
    return Response(status_code=204)


@router.post("/api/triggers/{trigger_id}/run", status_code=202)
async def run_trigger(request: Request, trigger_id: int) -> BatchRow:
    trigger = _trigger(request, trigger_id)
    if trigger.kind == "pr" and not request.app.state.config.pr_ready:
        raise HTTPException(
            _CONFLICT, "set TESTBENCH_REPO_URL and TESTBENCH_REPO_TOKEN"
        )
    return await request.app.state.runner.enqueue(  # type: ignore[no-any-return]
        trigger, now=datetime.now(UTC), force=True
    )


@router.get("/api/pr-access")
async def pr_access(request: Request) -> dict[str, bool]:
    config = request.app.state.config
    return {
        "repo_url": bool(config.repo_url),
        "repo_token": bool(config.repo_token and config.repo_token.get_secret_value()),
    }


@router.get("/api/batches")
async def list_batches(
    request: Request, trigger_id: int | None = None
) -> list[BatchRow]:
    return request.app.state.batches.batch_rows(trigger_id)  # type: ignore[no-any-return]


@router.post("/api/batches/{batch}/cancel")
async def cancel_batch(request: Request, batch: str) -> BatchRow:
    if request.app.state.batches.batch_row(batch) is None:
        raise HTTPException(_NOT_FOUND, "unknown batch")
    if not await request.app.state.runner.cancel(batch):
        raise HTTPException(_CONFLICT, "batch already ended")
    row: BatchRow = request.app.state.batches.batch_row(batch)
    return row


def _settings_out(request: Request) -> SettingsOut:
    config = request.app.state.config
    settings = request.app.state.triggers.settings(config.priced_models())
    return SettingsOut(**settings.model_dump(), price_roles=price_roles(config))


@router.get("/api/settings")
async def get_settings(request: Request) -> SettingsOut:
    return _settings_out(request)


@router.put("/api/settings")
async def put_settings(request: Request, data: Settings) -> SettingsOut:
    request.app.state.triggers.put_settings(
        data, request.app.state.config.priced_models()
    )
    return _settings_out(request)
