"""The per-job child process, ``python -m pypsa_app.worker.child <kind> <ref_id>``.

The exit code is a ``jobs.Outcome`` the worker applies to the job row: 0 means the row
is settled or there was nothing to do, 1 failed (retried after its backoff), 3 snooze
(retried after one lease, without counting the attempt).
"""

from __future__ import annotations

import logging
import signal
import sys
import uuid
from typing import TYPE_CHECKING

from pypsa_app.worker.jobs import CHILD_KINDS, child_entry
from pypsa_app.worker.jobs.run import WorkerStopping, deliver_stop
from pypsa_app.worker.scope import job_scope

if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import FrameType

    from pypsa_app.backend.settings import JobKind

logger = logging.getLogger(__name__)

_USAGE = (
    "usage: python -m pypsa_app.worker.child "
    f"({'|'.join(sorted(CHILD_KINDS))}) <ref_id>"
)


def _on_sigterm(signum: int, frame: FrameType | None) -> None:
    del signum, frame
    deliver_stop()


def _dispatch(kind: JobKind, ref_id: uuid.UUID) -> int:
    child = child_entry(kind)
    if kind in ("run", "settle", "proposal"):
        with job_scope(run_id=ref_id):
            return child(ref_id)
    with job_scope():
        return child(ref_id)


def main(argv: Sequence[str]) -> int:
    """Run the job named by ``argv``, ``<kind> <ref_id>`` of a child kind."""
    try:
        kind, raw_id = argv
        ref_id = uuid.UUID(raw_id)
    except ValueError:
        sys.stderr.write(f"{_USAGE}\n")
        return 2
    if kind not in CHILD_KINDS:
        sys.stderr.write(f"{_USAGE}\n")
        return 2
    previous = signal.signal(signal.SIGTERM, _on_sigterm)
    try:
        return _dispatch(kind, ref_id)
    except WorkerStopping:
        logger.info(
            "Stopped by the worker, the job is left for adoption",
            extra={"kind": kind, f"{kind}_id": str(ref_id)},
        )
        return 1
    except Exception:
        logger.exception(
            "Job child failed", extra={"kind": kind, f"{kind}_id": str(ref_id)}
        )
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
