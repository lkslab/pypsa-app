"""The board merge: catalogue entries and stored rows to the figures shown."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.boards import BoardFigure, HiddenFigure
from pypsa_app.backend.services.charts import render
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import title_of

if TYPE_CHECKING:
    from pypsa_app.backend.models.boards import BoardEntry
    from pypsa_app.backend.schemas.catalogue import CatalogueEntry
    from pypsa_app.backend.schemas.charts import ChartDefinition


def fingerprint(definition: ChartDefinition) -> str:
    """Sha256 hex of the render cache dump plus `style` and `echarts` when set."""
    data = render.cache_dump(definition)
    for name in ("style", "echarts"):
        value = getattr(definition, name, None)
        if value is not None:
            data[name] = definition.model_dump(mode="json")[name]
    dump = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(dump.encode()).hexdigest()


def merge(
    entries: list[CatalogueEntry], rows: list[BoardEntry]
) -> tuple[list[BoardFigure], list[HiddenFigure]]:
    """Lay stored rows over the catalogue: the figures shown and the hidden slots.

    A row whose slug the catalogue no longer draws is dropped but stays stored.
    The first figure with a given fingerprint wins.
    """
    by_slug = {row.slug: row for row in rows if row.slug is not None}
    figures: list[BoardFigure] = []
    hidden: list[HiddenFigure] = []
    seen: set[str] = set()

    def add(figure: BoardFigure) -> None:
        key = fingerprint(figure.definition)
        if key not in seen:
            seen.add(key)
            figures.append(figure)

    for entry in entries:
        if entry.definition is None:
            continue
        row = by_slug.get(entry.slug)
        if row is None:
            add(
                BoardFigure(
                    entry_id=entry.slug,
                    slug=entry.slug,
                    definition=entry.definition,
                    title=entry.title,
                    gist=entry.role,
                    origin="catalogue",
                )
            )
        elif row.definition is None:
            hidden.append(HiddenFigure(slug=entry.slug, title=entry.title))
        else:
            add(
                BoardFigure(
                    entry_id=entry.slug,
                    slug=entry.slug,
                    definition=parse_definition(row.definition),
                    title=entry.title,
                    gist=row.caption or entry.role,
                    origin="adjusted",
                )
            )

    appended = sorted((r for r in rows if r.slug is None), key=lambda r: r.position)
    for row in appended:
        if row.definition is None:
            continue
        definition = parse_definition(row.definition)
        add(
            BoardFigure(
                entry_id=str(row.id),
                slug=None,
                definition=definition,
                title=row.title or title_of(definition),
                gist=row.caption,
                origin=row.origin.value,
            )
        )
    return figures, hidden
