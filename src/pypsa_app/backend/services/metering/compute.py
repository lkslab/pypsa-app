"""Run compute samples as ledger rows."""

import logging
from decimal import Decimal

from sqlalchemy.orm import Session

from pypsa_app.backend.models import BackendType, ComputeBackendRow, Meter, Run
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.services.metering.ledger import record_sample
from runner.models import UsageSample

logger = logging.getLogger(__name__)

EXEC_RESOURCE = "run"


def run_meter(backend: ComputeBackendRow | None) -> Meter:
    """The meter a run on ``backend`` bills: Slurm is `compute`, else `exec`."""
    if backend is not None and backend.type is BackendType.SLURM_SSH:
        return Meter.COMPUTE
    return Meter.EXEC


def record_run_samples(db: Session, run: Run, samples: list[UsageSample]) -> int:
    """Write the new part of each cumulative sample of `run`, the rows written.

    A Slurm backend's samples are `compute` priced by the backend, the local
    backend's are `exec` priced by the exec-host rate. The caller commits.
    """
    if run.user_id is None:
        if samples:
            logger.warning("run %s has no user, its usage is not metered", run.id)
        return 0
    backend = run.backend
    meter = run_meter(backend)
    if backend is not None and meter is Meter.COMPUTE:
        resource = backend.name
        unit_price = prices.backend_unit_price(backend.name)
    else:
        resource = EXEC_RESOURCE
        unit_price = prices.exec_unit_price()
    written = 0
    for sample in samples:
        entry = record_sample(
            db,
            user_id=run.user_id,
            project_id=run.project_id,
            meter=meter,
            resource=resource,
            unit=sample.unit,
            unit_price=unit_price,
            source_kind="run",
            source_id=str(run.id),
            source_part=sample.job_id,
            quantity=Decimal(str(sample.quantity)),
            watermark=Decimal(str(sample.watermark)),
        )
        written += entry is not None
    return written
