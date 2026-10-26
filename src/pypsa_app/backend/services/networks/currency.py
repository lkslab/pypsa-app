"""The currency a project's records are costed in: its workflow profile's.

pypsa labels every cost `currency`. A record converted from a workflow's
output carries the model's ISO code in its stamp, and the chart layer letters
the records' costs with it (`services.charts.currency`). An upload carries
none: the app cannot tell what its author costed it in.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.kernel import workdir
from pypsa_app.backend.kernel.record import RECORD_FORMAT, read_stamp, restamp
from pypsa_app.backend.workflows.profile import resolve_workflow

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.network import NetworkEntry

logger = logging.getLogger(__name__)


def workflow_currency(url: str | None) -> str | None:
    """The ISO code the workflow at `url` costs in, `None` for an uncurated one."""
    profile = resolve_workflow(url).profile
    return profile.currency if profile else None


def backfill_currency(project: Project, entries: Iterable[NetworkEntry]) -> None:
    """Stamp the project's currency onto the ready records converted before
    stamps carried one, keeping each record's version.

    Once per record: a stamp that names a currency is left alone, as is one of
    an older format (its record reconverts anyway) and an upload's. A record
    that cannot be rewritten (a read-only mount) is logged and tried again on
    the next listing.
    """
    currency = workflow_currency(project.workflow_url)
    if currency is None:
        return
    for entry in entries:
        if entry.state != "ready" or entry.origin != "converted":
            continue
        try:
            record_dir = workdir.network_record_dir(project, entry.path)
        except workdir.NetworkNotFoundError:
            continue
        stamp = read_stamp(record_dir)
        if stamp is None or stamp.currency is not None or stamp.format != RECORD_FORMAT:
            continue
        try:
            restamp(record_dir, stamp.model_copy(update={"currency": currency}))
        except OSError:
            logger.warning(
                "Stamping a record's currency failed",
                extra={"project_id": str(project.id), "path": entry.path},
                exc_info=True,
            )
