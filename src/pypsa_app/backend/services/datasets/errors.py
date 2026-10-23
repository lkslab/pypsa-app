"""The dataset store's refusals."""

from __future__ import annotations

from pypsa_app.backend.errors import DomainError

__all__ = ["DatasetError", "DatasetNotFetchedError"]


class DatasetError(DomainError):
    """A dataset could not be resolved, read or fetched."""

    status_code = 422


class DatasetNotFetchedError(DatasetError):
    """A dataset the request needs is not in the store yet."""

    def __init__(self, name: str, version: str | None) -> None:
        at = f" {version}" if version else ""
        super().__init__(
            f"the dataset {name}{at} is not fetched yet; the app fetches it on "
            "first use, or run `scripts/sync_datasets.py --fetch`"
        )
        self.name = name
        self.version = version
