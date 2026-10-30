"""The exceptions `recordstats` raises, plain exceptions with no HTTP status.

The backend maps them to status codes in one table
(`backend.errors.RECORDSTATS_STATUS`). `detail` is written for the user and
names no path.
"""


class RecordStatsError(Exception):
    """A statistics read refused, with a message safe to show the user."""

    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(detail)


class RecordReadError(RecordStatsError):
    """A record could not be read or queried."""


class CorruptRecordError(RecordReadError):
    """A stored record is malformed, so part of it cannot be read."""


class StaleRecordError(RecordReadError):
    """The record was written by an older record format."""

    def __init__(self) -> None:
        super().__init__(
            "the record was written by an older record format and cannot be read"
        )


class ComponentNotFoundError(RecordStatsError):
    """The record holds no such component type."""


class AttributeNotFoundError(RecordStatsError):
    """A component the record holds names no such attribute."""


class FlatRecordRequired(RecordStatsError):  # noqa: N818
    """A read that serves a single-period deterministic record got another."""

    def __init__(self) -> None:
        super().__init__(
            "the record has several investment periods or scenarios; "
            "this read serves a single-period deterministic record"
        )


class StatisticsQueryError(RecordStatsError):
    """A statistics request the engine refuses."""
