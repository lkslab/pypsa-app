"""The protocol every chart source satisfies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel

    from pypsa_app.backend.schemas.charts import ChartSpec, Source


class ChartSource(Protocol):
    """A named way to read records into a tidy frame and draw it.

    `query_model` validates the source's query; which forms it draws and over how
    many networks is the `FORMS` table's business. `records` is aligned with
    `network_ids`.
    """

    @property
    def name(self) -> Source:
        """The registry key."""
        ...

    @property
    def description(self) -> str:
        """What the source reads, as the model and the UI read it."""
        ...

    @property
    def query_model(self) -> type[BaseModel]:
        """The query schema."""
        ...

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,
    ) -> ChartSpec:
        """Draw `query` as `form` over `records`, aligned with `network_ids`.

        `facet` splits the chart into panels, `parse_definition` refuses it
        for sources whose forms do not facet.
        """
        ...


class InputSource(Protocol):
    """A named way to read a run's input files into a drawing.

    The sibling of `ChartSource` for the files a run reads rather than the
    networks it writes: `render` gets the project workdir, and `files` names
    what it will read so the cache can key on their versions.
    """

    @property
    def name(self) -> Source:
        """The registry key."""
        ...

    @property
    def description(self) -> str:
        """What the source reads, as the model and the UI read it."""
        ...

    @property
    def query_model(self) -> type[BaseModel]:
        """The query schema."""
        ...

    def files(self, query: BaseModel, workdir: Path) -> list[Path]:
        """The files `render` would read for `query`, each existing, else a
        `ChartRenderError` naming the missing one."""
        ...

    def render(self, form: str, query: BaseModel, workdir: Path) -> ChartSpec:
        """Draw `query` as `form` from the run's files under `workdir`."""
        ...
