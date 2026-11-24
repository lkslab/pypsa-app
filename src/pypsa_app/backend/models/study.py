"""Agent studies and the runs that settle them."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, TIMESTAMP, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from pypsa_app.backend.models.base import Base, str_enum, utcnow
from pypsa_app.backend.models.runs import RunJobCauseClass


class Study(Base):
    """One study of an agent session, open until its `closed_at` is stamped.

    A session holds at most one open study. Closed studies stay as history.
    """

    __tablename__ = "studies"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="CASCADE"), index=True
    )
    # `{key: {value, why}}`, reassigned never mutated in place.
    specs: Mapped[Any] = mapped_column(JSON, default=dict)
    # The draft `Bundle.model_dump(mode="json")`, null until one is written.
    bundle: Mapped[Any | None] = mapped_column(JSON, default=None)
    # The latest `BundleReview` dump and the hash of the bundle it reviewed.
    review: Mapped[Any | None] = mapped_column(JSON, default=None)
    review_bundle_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, onupdate=utcnow
    )
    closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)
    # The run the study closed on, no FK so a deleted run keeps the history.
    result_run_id: Mapped[uuid.UUID | None] = mapped_column(default=None)


class StudyRun(Base):
    """One submitted bundle of a study, keyed by the run it dispatched.

    Settlement fills `verdict`, `findings`, `cause` and `settled_at`.
    """

    __tablename__ = "study_runs"

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True
    )
    study_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studies.id", ondelete="CASCADE"), index=True
    )
    # The submitted `Bundle.model_dump(mode="json")`.
    bundle: Mapped[Any] = mapped_column(JSON)
    # `VerifyNetwork.model_dump()` dicts, the paths settlement checks.
    verify: Mapped[Any] = mapped_column(JSON)
    trigger: Mapped[str | None] = mapped_column(String(16), default=None)
    # The `BundleReview` dump the submit went out under, null when unreviewed.
    review: Mapped[Any | None] = mapped_column(JSON, default=None)
    submitted_at: Mapped[datetime] = mapped_column(TIMESTAMP)
    # The `StudyVerdict` word, null until settled.
    verdict: Mapped[str | None] = mapped_column(String(16), default=None)
    # `Finding.model_dump()` dicts.
    findings: Mapped[Any] = mapped_column(JSON, default=list)
    cause: Mapped[RunJobCauseClass | None] = mapped_column(
        str_enum(RunJobCauseClass), default=None
    )
    settled_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)
