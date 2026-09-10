"""Resolver for the assistant's knowledge base.

The knowledge base is the zygon-knowledge tree, shipped inside the `pypsa_app`
package as the `knowledge` submodule, so the gitlink is its version pin.
`topics/`, `recipes/<book>/`, `methods/` and `data_quality/<model>/` hold the
YAML cards this module reads, next to the `baselines/`, `policy/` and
`basemaps/` trees other modules read. This module turns a slug into one parsed
card.

Everything is a pure function of a root directory, so the retrieval tools
built on top can be tested against a handful of fixture files. Cards are
parsed with `yaml.safe_load` on every call rather than cached, since each is a
few kilobytes and a turn reads only a handful.

Cards are written once for every model they apply to, as a `models[]` list;
`model_section` picks the entry for the network in front of the caller, and a
topic is listed for a model only when it carries one.

`KnowledgeError` messages are model-facing, handed to the assistant verbatim,
so they say what to call next and never carry a path.
"""

from pathlib import Path
from typing import Any, Literal

import yaml

Model = Literal["pypsa-eur", "pypsa-earth"]
RecipeBook = Literal["generation_conversion", "demand"]

_MISSING = (
    "The knowledge base is missing from this installation. "
    "Tell the user the assistant cannot consult its knowledge cards here."
)


class KnowledgeError(Exception):
    """A card could not be resolved or the knowledge base is not installed.

    The message is model-facing and safe to show, no filesystem paths.
    """


def is_checkout(root: Path) -> bool:
    """True when root holds a knowledge base."""
    return (root / "topics").is_dir()


def topics_dir(root: Path) -> Path:
    """The directory the topic cards live in, or the missing-installation error."""
    topics = root / "topics"
    if not topics.is_dir():
        raise KnowledgeError(_MISSING)
    return topics


def topic_index(root: Path) -> list[dict[str, Any]]:
    """Every topic card as a row, sorted by id, with its coverage per model."""
    rows = []
    for path in topics_dir(root).glob("*.yaml"):
        doc = _read(path)
        if doc is None:
            continue
        rows.append(
            {
                "id": doc.get("id", path.stem),
                "title": doc.get("title", ""),
                "question": doc.get("question", ""),
                "coverage": {
                    entry["model"]: entry.get("coverage", "")
                    for entry in doc.get("models") or []
                    if isinstance(entry, dict) and entry.get("model")
                },
            }
        )
    return sorted(rows, key=lambda row: row["id"])


def list_topics(root: Path, model: Model) -> list[dict[str, Any]]:
    """Topic cards that carry a section for `model`, as summary rows sorted by id."""
    return [
        {
            "id": row["id"],
            "title": row["title"],
            "coverage": row["coverage"][model],
            "question": row["question"],
        }
        for row in topic_index(root)
        if model in row["coverage"]
    ]


def load_topic(root: Path, slug: str) -> dict[str, Any]:
    """One topic card, every model section included."""
    return locate_topic(root, slug)[0]


def locate_topic(root: Path, slug: str) -> tuple[dict[str, Any], Path]:
    """`load_topic` plus the file the card came from, for a reader who asks."""
    topics = topics_dir(root)
    hit = _first(topics, topics / f"{slug}.yaml")
    if hit is None:
        msg = f"No topic '{slug}'; call list_topics"
        raise KnowledgeError(msg)
    return hit


def load_recipe(root: Path, book: RecipeBook, slug: str) -> dict[str, Any]:
    """One recipe card from a book, shared across models."""
    return locate_recipe(root, book, slug)[0]


def locate_recipe(
    root: Path, book: RecipeBook, slug: str
) -> tuple[dict[str, Any], Path]:
    """`load_recipe` plus the file the card came from."""
    recipes = root / "recipes"
    hit = _first(recipes, recipes / book / f"{slug}.yaml")
    if hit is None:
        msg = (
            f"No recipe '{slug}' in {book}; call get_topic_card for the "
            "recipes a topic names"
        )
        raise KnowledgeError(msg)
    return hit


def load_method(root: Path, slug: str) -> dict[str, Any]:
    """One method spec, as a flat file or a directory's spec.yaml."""
    return locate_method(root, slug)[0]


def locate_method(root: Path, slug: str) -> tuple[dict[str, Any], Path]:
    """`load_method` plus the file the spec came from."""
    methods = root / "methods"
    hit = _first(methods, methods / f"{slug}.yaml", methods / slug / "spec.yaml")
    if hit is None:
        msg = f"No method '{slug}'; call get_topic_card for the methods a topic names"
        raise KnowledgeError(msg)
    return hit


def load_country(root: Path, model: Model, iso2: str) -> dict[str, Any]:
    """A country's data-quality scorecard. The ISO2 code is case-insensitive."""
    return locate_country(root, model, iso2)[0]


def locate_country(root: Path, model: Model, iso2: str) -> tuple[dict[str, Any], Path]:
    """`load_country` plus the file the scorecard came from."""
    code = iso2.upper()
    countries = root / "data_quality" / model / "countries"
    hit = _first(countries, countries / f"{code}.yaml")
    if hit is None:
        msg = f"No data quality card for {code} in {model}"
        raise KnowledgeError(msg)
    return hit


def model_section(doc: dict[str, Any], model: Model) -> dict[str, Any]:
    """The `models[]` entry for a model in a topic, recipe or method card.

    Cards are written once for every model they apply to. A caller wants the
    one section that matches the network in front of it.
    """
    for entry in doc.get("models") or []:
        if isinstance(entry, dict) and entry.get("model") == model:
            return entry
    msg = f"{doc.get('id', 'This card')} has no {model} section"
    raise KnowledgeError(msg)


def _first(base: Path, *paths: Path) -> tuple[dict[str, Any], Path] | None:
    """The first path under `base` that parses as a YAML mapping, with the
    path itself, else None.

    Candidates are built by interpolating a slug, and slugs arrive as
    model-chosen tool arguments. Anything that lands outside `base` is a miss
    rather than a read.
    """
    for path in paths:
        if not _within(base, path):
            continue
        doc = _read(path)
        if doc is not None:
            return doc, path
    return None


def _within(base: Path, path: Path) -> bool:
    """True when path really sits inside base.

    A slug can attempt three escapes, `..` segments, an absolute slug (which
    makes pathlib's `/` discard the base outright), or a symlink pointing out
    of the tree. Resolving both sides settles the last two. The `..` case is
    rejected outright rather than resolved, since a card path that walks up
    and back down is a malformed slug either way.
    """
    if ".." in path.parts:
        return False
    try:
        return path.resolve().is_relative_to(base.resolve())
    except OSError:
        return False


def _read(path: Path) -> dict[str, Any] | None:
    """Parse a card, or None when it is absent or not a mapping."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        doc = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        msg = f"The knowledge card '{path.name}' is malformed and cannot be read"
        raise KnowledgeError(msg) from exc
    return doc if isinstance(doc, dict) else None
