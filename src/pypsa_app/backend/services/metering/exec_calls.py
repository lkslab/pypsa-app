"""The exec-call meter, one ledger row per tool call or dry run on the exec host."""

import asyncio
import logging
from decimal import Decimal

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Meter
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.services.metering.ledger import record_usage
from pypsa_app.backend.services.metering.llm import (
    UsageContext,
    current_usage_context,
)
from runner.calls.call import ExecResult

logger = logging.getLogger(__name__)


def _write(ctx: UsageContext, job_class: str, quantity: Decimal, call_id: str) -> None:
    with new_session() as db:
        record_usage(
            db,
            user_id=ctx.user_id,
            project_id=ctx.project_id,
            meter=Meter.EXEC,
            resource=job_class,
            unit="core_second",
            quantity=quantity,
            unit_price=prices.exec_unit_price(),
            source_kind="exec_call",
            source_id=call_id,
        )
        db.commit()


async def record_exec_call(job_class: str, result: ExecResult, call_id: str) -> None:
    """Write the call's VM core-seconds against the turn's user, never raising.

    A call without a usage context or without VM seconds writes nothing.
    """
    quantity = Decimal(str(result.vm_seconds)) * result.vm_cpus
    if quantity <= 0:
        return
    ctx = current_usage_context()
    if ctx is None:
        logger.warning("Exec call outside a usage context, not metered")
        return
    try:
        await asyncio.to_thread(_write, ctx, job_class, quantity, call_id)
    except Exception:
        logger.exception("Failed to write exec call usage")
