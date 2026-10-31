"""What of a knowledge card or a policy table the model is allowed to see.

`agent_contract.knowledge` hands back whole typed cards and `agent.registry` whole CSV
tables. These pure functions project them into the dicts the retrieval tools
return, under two rules. One card per call, never a top-k dump, so the model
reads what it retrieved instead of skimming ten near-matches. And the honest
part of a card comes first: a topic leads with `approach`, `trade_offs` and
`limitations`, so what the model cannot do lands before the wiring.

Cards are written for several models at once. A projection returns only the
section for the model in front of the user, so an earth-only carrier can never
be read as advice about a eur network.

Every function raises `KnowledgeError` or `RegistryError`, whose messages are
model-facing and name a card or the next call, never a path. The tool layer
turns both into a retry.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_contract import knowledge
from agent_contract.knowledge import CARRIER_BOOKS, CarrierBook, KnowledgeError, Model
from pypsa_app.backend.agent.registry import (
    RegistryError,
    Table,
    coverage,
    query,
    resolve_technology,
)
from pypsa_app.backend.services.charts.presets import PRESETS

ROW_CAP = 40

# Country is left off, since the query already names it or `_via` names the bloc.
MODEL_FACING_COLUMNS: tuple[str, ...] = (
    "record_id",
    "technology",
    "model_carrier",
    "year",
    "scenario",
    "value",
    "unit",
    "basis",
    "scope_note",
    "instrument_name",
    "mechanism",
    "type",
    "status",
    "capacity_value",
    "capacity_unit",
    "support_value",
    "support_unit",
    "source",
    "source_url",
    "confidence",
    "notes",
    "_via",
    "_flag",
)

COVERAGE_NOTE = (
    "complete or partial: the table has rows worth querying. seed: coverage "
    "is thin, say so rather than treating it as complete. missing: nothing "
    "was collected for that table, say the country has no rows here, never "
    "that the country has no policy."
)

_ISO2_LENGTH = 2


def topic_rows(root: Path, model: Model) -> list[dict[str, str]]:
    """Summary rows of the topics that cover `model`."""
    return [
        {"id": topic.id, "title": topic.title, "question": topic.question}
        for topic in knowledge.list_topics(root)
        if any(section.model == model for section in topic.models)
    ]


def topic_card(root: Path, model: Model, slug: str) -> dict[str, Any]:
    """One topic as it applies to `model`, honest parts first."""
    topic = knowledge.load_topic(root, slug)
    section = _section(topic.section, model)
    dump = section.model_dump(mode="json")
    presets = [
        {
            "id": plot.id,
            "role": plot.role,
            "purpose": preset.purpose,
            "source": preset.source,
            "form": preset.form,
            "query": dict(preset.query),
        }
        for plot in section.plots
        if (preset := PRESETS.get(plot.id))
    ]
    return {
        "approach": dump["approach"],
        "trade_offs": dump["trade_offs"],
        "limitations": dump["limitations"],
        "id": topic.id,
        "title": topic.title,
        "question": topic.question,
        "when_to_use": topic.when_to_use,
        "methods": dump["methods"],
        "defaults": dump["defaults"],
        "presets": presets,
        "version_anchor": dump["version_anchor"],
    }


def carrier_rows(root: Path, model: Model) -> dict[CarrierBook, list[dict[str, str]]]:
    """Summary rows of the carriers that cover `model`, grouped by book."""
    rows: dict[CarrierBook, list[dict[str, str]]] = {b: [] for b in CARRIER_BOOKS}
    for carrier in knowledge.list_carriers(root):
        if any(section.model == model for section in carrier.models):
            rows[carrier.book].append({"id": carrier.id, "title": carrier.title})
    return rows


def carrier_card(
    root: Path, model: Model, slug: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """One carrier reduced to `model`'s section."""
    carrier = knowledge.load_carrier(root, slug, book)
    section = _section(carrier.section, model)
    return {
        "id": carrier.id,
        "book": carrier.book,
        "title": carrier.title,
        "summary": carrier.summary,
        "when_to_use": carrier.when_to_use,
        "section": section.model_dump(mode="json", exclude={"model"}),
    }


def method_card(root: Path, model: Model, slug: str) -> dict[str, Any]:
    """One method spec reduced to `model`'s section."""
    method = knowledge.load_method(root, slug)
    section = _section(method.section, model)
    return {
        "id": method.id,
        "title": method.title,
        "family": method.family,
        "what": method.what,
        "when_to_use": method.when_to_use,
        "notes": method.notes,
        "section": section.model_dump(mode="json", exclude={"model"}),
    }


def data_quality_card(root: Path, model: Model, iso2: str) -> dict[str, Any]:
    """One country's data-quality scorecard, by ISO2 code."""
    code = iso2.strip()
    if len(code) != _ISO2_LENGTH or not code.isalpha():
        msg = (
            f"Pass a two-letter ISO 3166-1 country code, not {iso2!r} "
            "(Germany is DE, Nigeria is NG)."
        )
        raise KnowledgeError(msg)
    card = knowledge.load_data_quality(root, model, code)
    return card.model_dump(mode="json", exclude_none=True)


def policy_coverage(root: Path, country: str) -> dict[str, Any]:
    """The country's per-table coverage verdicts, and how to read them."""
    verdicts = coverage(root, country)
    return {
        "country": country.strip().upper(),
        "coverage": dict(verdicts),
        "note": COVERAGE_NOTE,
    }


def policy_rows(
    root: Path,
    country: str,
    table: Table,
    *,
    year: int | None,
    technology: str | None,
    scenario: str | None,
) -> dict[str, Any]:
    """One policy table's rows for a country, trimmed and capped."""
    canonical: str | None = None
    if technology is not None:
        canonical = resolve_technology(root, technology)
        if canonical is None:
            msg = (
                f"'{technology}' is not a known technology token or alias. "
                "Pass a taxonomy token (e.g. 'wind_offshore') or one of its "
                "aliases (e.g. 'offshore')."
            )
            raise RegistryError(msg)
    rows = query(
        root, country, table, year=year, technology=canonical, scenario=scenario
    )
    total = len(rows)
    trimmed = [_trim_row(row) for row in rows[:ROW_CAP]]
    note = ""
    if total > ROW_CAP:
        note = (
            f"Showing the first {ROW_CAP} of {total} rows. Narrow the query by "
            "technology or year to see the rest."
        )
    return {
        "country": country.strip().upper(),
        "table": table,
        "technology": canonical,
        "total": total,
        "rows": trimmed,
        "note": note,
    }


def _section[S](pick: Callable[[Model], S], model: Model) -> S:
    """The card's section for `model`, or an error that stops the carry-over."""
    try:
        return pick(model)
    except KnowledgeError as e:
        msg = f"{e}. Do not carry it over to {model}."
        raise KnowledgeError(msg) from e


def _trim_row(row: dict[str, str]) -> dict[str, str]:
    """A row reduced to the model-facing columns, empty strings dropped."""
    return {
        col: row[col] for col in MODEL_FACING_COLUMNS if col in row and row[col] != ""
    }
