"""Resolver for the assistant's knowledge base.

The knowledge base is a pinned checkout of the zygon-knowledge repo: `topics/`,
`carriers/<book>/`, `methods/` and `data_quality/<model>/` hold the YAML cards
this module reads, next to the `baselines/`, `policy/` and `basemaps/` trees
other modules read. This module fetches that checkout to disk at
`KNOWLEDGE_REV` and turns a slug into one parsed card.

Everything below the fetch is a pure function of a root directory, so the
retrieval tools built on top can be tested against a handful of fixture files
instead of a clone. Cards are parsed with `yaml.safe_load` on every call rather
than cached, since each is a few kilobytes and a turn reads only a handful.

Cards are written once for every model they apply to, as a `models[]` list;
`model_section` picks the entry for the network in front of the caller, and a
topic is listed for a model only when it carries one.

`KnowledgeError` messages are model-facing, handed to the assistant verbatim,
so they say what to call next and never carry a path or a token.
"""

import base64
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Literal, get_args

import yaml

logger = logging.getLogger(__name__)

KNOWLEDGE_REPO_URL = "https://github.com/lkslab/zygon-knowledge.git"
KNOWLEDGE_REV = "8809a8cfa8157813074afce2e656af9be37baf15"

Model = Literal["pypsa-eur", "pypsa-earth"]
CarrierBook = Literal["generation_conversion", "demand"]
# The two books, in the order list_carriers groups them and locate_carrier
# searches them. Shared with the referee's citation check and the Context tab.
CARRIER_BOOKS: tuple[CarrierBook, ...] = get_args(CarrierBook)

# Credentials embedded in a URL, as git echoes them back in its diagnostics.
_USERINFO = re.compile(r"://[^@/\s]+@")

_FETCH_FAILED = (
    "The knowledge base could not be fetched. "
    "Server: set KNOWLEDGE_REPO_TOKEN. "
    "Local: make sure git can read lkslab/zygon-knowledge."
)


class KnowledgeError(Exception):
    """A card could not be resolved or the knowledge base could not be fetched.

    The message is model-facing and safe to show, no filesystem paths, no token.
    """


def ensure_knowledge(root: Path, token: str | None) -> Path:
    """Make `root` a checkout of the knowledge repo at KNOWLEDGE_REV.

    A no-op when root is already at that commit. Otherwise the repo is fetched
    into `root` itself (init, fetch, detached checkout, clean), never staged
    elsewhere and renamed in, because in server mode root is a bind mount and
    renaming onto a mountpoint fails with EBUSY. Every step is idempotent, so a
    failed attempt leaves a directory the next call can pick up and finish.
    Submodules are deliberately left uninitialised.

    This shells out to git, so callers on the event loop run it in a thread.
    """
    if _head_sha(root) == KNOWLEDGE_REV:
        return root

    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", token=token)
    # Branch heads rather than the bare sha, since fetching a commit by name
    # needs uploadpack.allowReachableSHA1InWant on the server side.
    _git(
        root,
        "fetch",
        "-q",
        KNOWLEDGE_REPO_URL,
        "+refs/heads/*:refs/remotes/origin/*",
        token=token,
        env=_auth_env(token),
    )
    _git(root, "checkout", "-q", "--force", "--detach", KNOWLEDGE_REV, token=token)
    # Files that existed at the old rev but not this one are untracked now, and
    # root is app-owned, so removing everything git does not know about is safe.
    _git(root, "clean", "-qfdx", token=token)
    logger.info("Fetched knowledge base at %s", KNOWLEDGE_REV)
    return root


def is_checkout(root: Path) -> bool:
    """True when root holds a knowledge base, pinned or an operator's working copy."""
    return topics_dir(root).is_dir()


def topics_dir(root: Path) -> Path:
    """The directory the topic cards live in."""
    return root / "topics"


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


def _auth_env(token: str | None) -> dict[str, str]:
    """Git config that authenticates one invocation, as actions/checkout does.

    The token travels as an environment-scoped `http.<host>.extraheader` so it
    never enters a URL. It is not in git's argv, where `ps` would show it, and
    not in `.git/config`, which on a shared volume is readable by the sandbox
    the model writes code for. Only https github URLs get a header, a file://
    URL such as in tests or a local mirror needs none.
    """
    if not token or not KNOWLEDGE_REPO_URL.startswith("https://"):
        return {}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
    }


def _head_sha(root: Path) -> str | None:
    """HEAD of the checkout at root, or None when there is no readable one."""
    if not (root / ".git").exists():
        return None
    try:
        result = _git(root, "rev-parse", "HEAD")
    except KnowledgeError:
        return None
    return result.strip() or None


def _git(
    cwd: Path,
    *args: str,
    token: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Run git, returning stdout and raising the fetch error on any failure.

    git's own diagnostics are logged rather than raised, since the assistant
    gets the fixed _FETCH_FAILED text, and are redacted on the way to the log
    in case a remote it echoes back ever carries credentials.
    """
    try:
        result = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=cwd,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        logger.warning("git %s failed: %s", args[0], _redact(str(exc), token))
        raise KnowledgeError(_FETCH_FAILED) from exc
    if result.returncode != 0:
        logger.warning("git %s failed: %s", args[0], _redact(result.stderr, token))
        raise KnowledgeError(_FETCH_FAILED)
    return result.stdout


def _redact(text: str, token: str | None) -> str:
    """Strip the token and any URL userinfo from text bound for the log."""
    if token:
        text = text.replace(token, "***")
    return _USERINFO.sub("://***@", text.strip())
