"""The board merge is pure: catalogue entries and rows in, figures out."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.models import BoardEntry
from pypsa_app.backend.models.boards import EntryOrigin
from pypsa_app.backend.schemas.chart_style import ChartStyle
from pypsa_app.backend.services.boards.merge import fingerprint, merge
from pypsa_app.backend.services.charts import render
from pypsa_app.backend.services.charts.catalogue import catalogue
from pypsa_app.backend.services.charts.registry import title_of
from tests.support.catalogue import make

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.catalogue import CatalogueEntry
    from pypsa_app.backend.schemas.charts import ChartDefinition


def entries() -> list[CatalogueEntry]:
    return catalogue(make(), "n")


def drawable(items: list[CatalogueEntry]) -> list[CatalogueEntry]:
    return [e for e in items if e.definition is not None]


def variant(items: list[CatalogueEntry]) -> ChartDefinition:
    week = next(e for e in items if e.slug == "balance-week")
    return week.definition.model_copy(update={"fold": 3})


def row(
    *,
    slug: str | None = None,
    definition: ChartDefinition | None = None,
    position: int = 0,
    caption: str | None = None,
) -> BoardEntry:
    return BoardEntry(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        scope_kind="network",
        scope_id="n",
        position=position,
        slug=slug,
        definition=definition.model_dump(mode="json") if definition else None,
        fingerprint=fingerprint(definition) if definition else None,
        caption=caption,
        origin=EntryOrigin.ASKED,
    )


def test_catalogue_only_board_keeps_catalogue_order() -> None:
    items = entries()
    figures, hidden = merge(items, [])
    assert [f.entry_id for f in figures] == [e.slug for e in drawable(items)]
    assert {f.origin for f in figures} == {"catalogue"}
    assert figures[0].title == items[0].title
    assert figures[0].gist == items[0].role
    assert hidden == []


def test_appended_row_comes_after_the_catalogue() -> None:
    items = entries()
    other = variant(items)
    stored = row(definition=other, caption="mine")
    figures, _ = merge(items, [stored])
    assert len(figures) == len(drawable(items)) + 1
    last = figures[-1]
    assert last.entry_id == str(stored.id)
    assert last.slug is None
    assert last.title == title_of(other)
    assert last.gist == "mine"


def test_slug_row_with_definition_replaces_its_slot() -> None:
    items = entries()
    base = drawable(items)
    target = base[2]
    other = target.definition.model_copy(update={"fold": 3})
    figures, hidden = merge(items, [row(slug=target.slug, definition=other)])
    assert [f.entry_id for f in figures] == [e.slug for e in base]
    slot = figures[2]
    assert slot.origin == "adjusted"
    assert slot.definition == other
    assert slot.gist == target.role
    assert slot.title == target.title
    assert hidden == []


def test_slug_row_without_definition_hides_its_slot() -> None:
    items = entries()
    base = drawable(items)
    figures, hidden = merge(items, [row(slug=base[1].slug)])
    assert base[1].slug not in [f.entry_id for f in figures]
    assert [(h.slug, h.title) for h in hidden] == [(base[1].slug, base[1].title)]


def test_hidden_slug_survives_a_redefinition() -> None:
    items = entries()
    base = drawable(items)
    stored = row(slug=base[1].slug)
    redefined = [
        e.model_copy(update={"definition": e.definition.model_copy(update={"fold": 5})})
        if e.slug == base[1].slug
        else e
        for e in items
    ]
    figures, hidden = merge(redefined, [stored])
    assert base[1].slug not in [f.entry_id for f in figures]
    assert [h.slug for h in hidden] == [base[1].slug]


def test_row_for_a_gone_slug_is_dropped() -> None:
    items = entries()
    other = variant(items)
    figures, hidden = merge(items, [row(slug="gone", definition=other)])
    assert [f.entry_id for f in figures] == [e.slug for e in drawable(items)]
    assert hidden == []


def test_fingerprint_ignores_absent_style_but_tells_a_restyled_copy_apart() -> None:
    plain = drawable(entries())[0].definition
    assert (
        fingerprint(plain)
        == hashlib.sha256(
            json.dumps(
                render.cache_dump(plain), sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()
    )
    styled = plain.model_copy(update={"style": ChartStyle(colors={"wind": "red"})})
    patched = plain.model_copy(update={"echarts": {"animation": False}})
    assert len({fingerprint(plain), fingerprint(styled), fingerprint(patched)}) == 3
    figures, _ = merge(entries(), [row(definition=styled)])
    assert len(figures) == len(drawable(entries())) + 1


def test_fingerprint_duplicate_shows_once() -> None:
    items = entries()
    same = drawable(items)[0].definition
    figures, _ = merge(items, [row(definition=same), row(definition=same)])
    assert len(figures) == len(drawable(items))
    assert figures[0].origin == "catalogue"
    other = variant(items)
    figures, _ = merge(items, [row(definition=other), row(definition=other)])
    assert len(figures) == len(drawable(items)) + 1
