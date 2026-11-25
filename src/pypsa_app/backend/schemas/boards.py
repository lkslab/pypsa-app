"""Board wire types: the figures a record's board shows and how one is placed."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.schemas.catalogue import CatalogueEntry  # noqa: TC001
from pypsa_app.backend.schemas.charts import ChartDefinition  # noqa: TC001

__all__ = [
    "AddEntry",
    "Board",
    "BoardFigure",
    "BoardOrder",
    "FigureOrigin",
    "HiddenFigure",
    "PlaceDefinition",
    "PlaceEntry",
    "PlaceItem",
    "PlacedEntry",
    "ScopeKind",
]

type ScopeKind = Literal["network", "run", "compare", "map"]
type FigureOrigin = Literal["catalogue", "asked", "adjusted", "added"]


class BoardFigure(BaseModel):
    """One figure on a board: `slug` is set for a catalogue slot."""

    entry_id: str
    slug: str | None
    definition: ChartDefinition
    title: str
    gist: str | None
    origin: FigureOrigin


class HiddenFigure(BaseModel):
    """A catalogue slot the user hid."""

    slug: str
    title: str


class Board(BaseModel):
    """A record's board: its figures, the hidden slots and the skipped entries."""

    scope_kind: ScopeKind
    scope_id: str
    name: str
    version: str
    figures: list[BoardFigure]
    hidden: list[HiddenFigure]
    skipped: list[CatalogueEntry]


class AddEntry(BaseModel):
    """A figure the user adds to a board by hand, with the title they gave it."""

    model_config = ConfigDict(extra="forbid")

    definition: ChartDefinition
    title: str = Field(min_length=1)
    caption: str | None = None


class BoardOrder(BaseModel):
    """The appended entry ids of a board, in the order to store them."""

    model_config = ConfigDict(extra="forbid")

    entry_ids: list[str]


class PlaceDefinition(BaseModel):
    """A figure to place on a board, or to swap in for the entry `replace`."""

    model_config = ConfigDict(extra="forbid")

    definition: ChartDefinition
    caption: str | None = None
    replace: str | None = None


class PlaceEntry(BaseModel):
    """A figure already on the board, pointed at by its slug or row id."""

    model_config = ConfigDict(extra="forbid")

    entry: str = Field(min_length=1)


type PlaceItem = PlaceDefinition | PlaceEntry


class PlacedEntry(BaseModel):
    """What one placed item became: a new entry, or one already on the board."""

    entry_id: str
    title: str
    gist: str | None
    origin: FigureOrigin
    existing: bool
