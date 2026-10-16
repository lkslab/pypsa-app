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
    """The record was written by an older record format and must be re-imported."""

    def __init__(self) -> None:
        super().__init__("the network was stored by an older app version; re-import it")


class ComponentNotFoundError(RecordStatsError):
    """The record holds no such component type."""


class StatisticsQueryError(RecordStatsError):
    """A statistics request the engine refuses."""
