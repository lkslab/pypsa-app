"""Resolver for the assistant's knowledge base.

The knowledge base is the zygon-knowledge tree, shipped inside the `pypsa_app`
package as the `knowledge` submodule, so the gitlink is its version pin.
`topics/`, `carriers/<book>/`, `methods/` and `data_quality/<model>/` hold the
YAML cards this module reads, `toymodels/` the playground's toy models (an
index, then per model a card, the code, the solved numbers and figure.json
charts), next to the `policy/` and `basemaps/` trees other modules read. This
module turns a slug into one parsed card.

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
from typing import Any, Final, Literal, get_args

import yaml

Model = Literal["pypsa-eur", "pypsa-earth"]
CarrierBook = Literal["generation_conversion", "demand"]
# The countries a study covers: every one the model has, or an ISO-2 list.
ALL_COUNTRIES: Final = "all"
Countries = list[str] | Literal["all"]
# The sectors a study couples: every one the model has, or a list of pypsa-eur
# sector toggles, ["electricity"] for power only.
ALL_SECTORS: Final = "all"
Sectors = list[str] | Literal["all"]
# The two books, in the order list_carriers groups them and locate_carrier
# searches them. Shared with the referee's citation check and the Context tab.
CARRIER_BOOKS: tuple[CarrierBook, ...] = get_args(CarrierBook)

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
    """Every topic card as a row, sorted by id, with the models it has a section for."""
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
                "models": [
                    entry["model"]
                    for entry in doc.get("models") or []
                    if isinstance(entry, dict) and entry.get("model")
                ],
            }
        )
    return sorted(rows, key=lambda row: row["id"])


def list_topics(root: Path, model: Model) -> list[dict[str, Any]]:
    """Topic cards that carry a section for `model`, as summary rows sorted by id."""
    return [
        {
            "id": row["id"],
            "title": row["title"],
            "question": row["question"],
        }
        for row in topic_index(root)
        if model in row["models"]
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


def carriers_dir(root: Path) -> Path:
    """The directory the carrier books live in."""
    return root / "carriers"


def carrier_index(root: Path) -> list[dict[str, Any]]:
    """Every carrier card as a row sorted by book then id, with the models it covers."""
    rows = []
    for book in CARRIER_BOOKS:
        for path in (carriers_dir(root) / book).glob("*.yaml"):
            doc = _read(path)
            if doc is None:
                continue
            rows.append(
                {
                    "id": doc.get("id", path.stem),
                    "book": book,
                    "title": doc.get("title", ""),
                    "summary": " ".join(str(doc.get("summary", "")).split()),
                    "models": [
                        entry["model"]
                        for entry in doc.get("models") or []
                        if isinstance(entry, dict) and entry.get("model")
                    ],
                }
            )
    return sorted(rows, key=lambda row: (row["book"], row["id"]))


def list_carriers(root: Path, model: Model) -> dict[str, list[dict[str, str]]]:
    """Carrier cards that carry a section for `model`, id and title, grouped by book.

    Kept to id and title on purpose: the base holds ~150 cards and the scoper
    reads the whole list before opening one, so every extra column is paid
    150 times. The title names the technology; get_carrier has the summary.
    """
    grouped: dict[str, list[dict[str, str]]] = {book: [] for book in CARRIER_BOOKS}
    for row in carrier_index(root):
        if model in row["models"]:
            grouped[row["book"]].append({"id": row["id"], "title": row["title"]})
    return grouped


def load_carrier(
    root: Path, slug: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """One carrier card, shared across models; the book is found when not given."""
    return locate_carrier(root, slug, book)[0]


def locate_carrier(
    root: Path, slug: str, book: CarrierBook | None = None
) -> tuple[dict[str, Any], Path]:
    """`load_carrier` plus the file the card came from, whose parent is its book.

    Card ids are unique across the two books, so a caller need not know which
    one holds a card; passing `book` only narrows the search.
    """
    carriers = carriers_dir(root)
    books = (book,) if book else CARRIER_BOOKS
    hit = _first(carriers, *(carriers / b / f"{slug}.yaml" for b in books))
    if hit is None:
        where = f" in {book}" if book else ""
        msg = f"No carrier card '{slug}'{where}; call list_carriers"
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


def list_countries(root: Path, model: Model) -> list[str]:
    """The ISO-2 codes with a data-quality card for `model`, sorted.

    The cards mirror the model's default country list, so this is what
    "all countries" resolves to.
    """
    countries = root / "data_quality" / model / "countries"
    return sorted(
        path.stem
        for path in countries.glob("*.yaml")
        if len(path.stem) == 2  # noqa: PLR2004 an ISO-2 code
    )


def model_section(doc: dict[str, Any], model: Model) -> dict[str, Any]:
    """The `models[]` entry for a model in a topic, carrier or method card.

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


# --- toy models -------------------------------------------------------------

_NO_TOYMODELS = (
    "The toy models are missing from this installation. "
    "Tell the user the playground cannot open its models here."
)


def toymodels_dir(root: Path) -> Path:
    """The directory the toy models live in, or the missing-installation error."""
    toymodels = root / "toymodels"
    if not (toymodels / "index.yaml").is_file():
        raise KnowledgeError(_NO_TOYMODELS)
    return toymodels


def toymodel_index(root: Path) -> list[dict[str, Any]]:
    """The rows of `toymodels/index.yaml`, in the order the index lists them.

    Each row carries the model's id, title, summary, concepts, the questions
    it answers, its figures (id and what each shows), the ids of its headline
    numbers, its runtime and the models it builds on.
    """
    doc = _read(toymodels_dir(root) / "index.yaml")
    rows = doc.get("models") if doc else None
    if not isinstance(rows, list):
        msg = "The toy model index is malformed and cannot be read"
        raise KnowledgeError(msg)
    return [row for row in rows if isinstance(row, dict) and row.get("id")]


def locate_toymodel(root: Path, slug: str) -> tuple[dict[str, Any], Path]:
    """One toy model's card plus the file it came from; a miss names the index."""
    base = toymodels_dir(root)
    hit = _first(base, base / slug / "card.yaml")
    if hit is None:
        msg = f"No toy model '{slug}'; call list_toy_models"
        raise KnowledgeError(msg)
    return hit


def load_toymodel(root: Path, slug: str) -> dict[str, Any]:
    """One toy model's card."""
    return locate_toymodel(root, slug)[0]


def toymodel_results(root: Path, slug: str) -> dict[str, Any]:
    """The toy model's generated `results.yaml`: `numbers` and run `meta`.

    Empty when the model has not been run (no results file), never an error:
    the card still explains the model.
    """
    base = toymodels_dir(root)
    hit = _first(base, base / slug / "results.yaml")
    return hit[0] if hit is not None else {}


def toymodel_code(root: Path, slug: str) -> str:
    """The toy model's `model.py`, verbatim."""
    base = toymodels_dir(root)
    path = base / slug / "model.py"
    if not _within(base, path) or not path.is_file():
        msg = f"No toy model '{slug}'; call list_toy_models"
        raise KnowledgeError(msg)
    return path.read_text(encoding="utf-8")


def toymodel_figure(root: Path, slug: str, figure_id: str) -> bytes:
    """The committed `figures/<figure_id>.json` of a toy model, as bytes."""
    base = toymodels_dir(root)
    path = base / slug / "figures" / f"{figure_id}.json"
    if not _within(base, path) or not path.is_file():
        msg = (
            f"Toy model '{slug}' has no figure '{figure_id}'; "
            "open_toy_model lists its figures"
        )
        raise KnowledgeError(msg)
    return path.read_bytes()
