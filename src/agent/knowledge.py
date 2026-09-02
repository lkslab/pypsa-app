"""Resolver for the assistant's knowledge base.

The knowledge base is a pinned checkout of the zygon-knowledge repo: a tree of
YAML cookbook cards under `cookbooks/`. This module owns two things and nothing
else — getting that checkout onto disk at `KNOWLEDGE_REV`, and turning a
(model, book, slug) triple into one parsed card.

Everything below the fetch is a pure function of a root directory, so the
retrieval tools built on top can be tested against a handful of fixture files
instead of a clone. Cards are read with `yaml.safe_load` on every call: they are
a few kilobytes each and a turn reads a handful, so caching would buy nothing.

Resolution follows zygon's own fallback order. A v2 card sits at the natural
path; the older prose cards live on a `v1/` shelf beside it and are still worth
returning for topics (they carry a coverage assessment) but never for methods,
where "v1" means "no executable spec".

`KnowledgeError` messages are model-facing: they are handed to the assistant
verbatim, so they say what to call next and never carry a path or a token.
"""

import base64
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Literal

import yaml

logger = logging.getLogger(__name__)

KNOWLEDGE_REPO_URL = "https://github.com/lkslab/zygon-knowledge.git"
KNOWLEDGE_REV = "b0aa5d8ba5cc30f44641a698a355f30e0cff54b1"

Model = Literal["pypsa-eur", "pypsa-earth"]
RecipeBook = Literal["generation_conversion", "demand"]

# The topics directory doubles as the home of a capability index that is not a
# topic card.
_TOPIC_INDEX = "FUNCTIONALITY.yaml"

# Credentials embedded in a URL, as git echoes them back in its diagnostics.
_USERINFO = re.compile(r"://[^@/\s]+@")

_FETCH_FAILED = (
    "The knowledge base could not be fetched. "
    "Server: set KNOWLEDGE_REPO_TOKEN. "
    "Local: make sure git can read lkslab/zygon-knowledge."
)


class KnowledgeError(Exception):
    """A card could not be resolved or the knowledge base could not be fetched.

    The message is model-facing and safe to show: no filesystem paths, no token.
    """


def ensure_knowledge(root: Path, token: str | None) -> Path:
    """Make `root` a checkout of the knowledge repo at KNOWLEDGE_REV.

    A no-op when root is already at that commit. Otherwise the repo is fetched
    into `root` itself — init, fetch, detached checkout, clean — never staged
    elsewhere and renamed in: in server mode root is a bind mount, and renaming
    onto a mountpoint fails with EBUSY. Every step is idempotent, so a failed
    attempt leaves a directory the next call can pick up and finish. Submodules
    are deliberately left uninitialised.

    Blocking: this shells out to git. Callers on the event loop run it in a
    thread.
    """
    if _head_sha(root) == KNOWLEDGE_REV:
        return root

    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", token=token)
    # Branch heads rather than the bare sha: fetching a commit by name needs
    # uploadpack.allowReachableSHA1InWant on the server side.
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


def list_topics(root: Path, model: Model) -> list[dict[str, Any]]:
    """Topic cards for a model as summary rows, sorted by rank.

    Merges the v2 cards with the v1 shelf so the assistant sees one list and can
    tell from `schema_version` and `coverage` how much is actually there.
    """
    topics_dir = _cookbooks(root) / model / "topics"
    rows = []
    for path in [*topics_dir.glob("*.yaml"), *(topics_dir / "v1").glob("*.yaml")]:
        if path.name == _TOPIC_INDEX:
            continue
        doc = _read(path)
        if doc is None:
            continue
        rows.append(
            {
                "rank": doc.get("rank", 0),
                "id": doc.get("id", path.stem),
                "title": doc.get("title", ""),
                "schema_version": doc.get("schema_version", 1),
                "coverage": doc.get("coverage", ""),
                # v1 cards predate the question field.
                "question": doc.get("question", ""),
            }
        )
    return sorted(rows, key=lambda row: (row["rank"], row["id"]))


def load_topic(root: Path, model: Model, slug: str) -> dict[str, Any]:
    """One topic card, v2 preferred over the v1 shelf.

    `schema_version` is always set on the result, defaulting to 1 for the older
    cards that predate the field.
    """
    topics_dir = _cookbooks(root) / model / "topics"
    doc = _first(
        topics_dir, topics_dir / f"{slug}.yaml", topics_dir / "v1" / f"{slug}.yaml"
    )
    if doc is None:
        msg = f"No topic '{slug}' for {model}; call list_topics"
        raise KnowledgeError(msg)
    doc.setdefault("schema_version", 1)
    return doc


def load_recipe(
    root: Path, model: Model, book: RecipeBook, slug: str
) -> dict[str, Any]:
    """One recipe card from a book, model-specific copy preferred.

    Books hold a shared card at the root and, where a model needs its own take,
    an overriding copy under the model directory.
    """
    cookbooks = _cookbooks(root)
    doc = _first(
        cookbooks,
        cookbooks / model / book / f"{slug}.yaml",
        cookbooks / book / f"{slug}.yaml",
    )
    if doc is None:
        msg = f"No recipe '{slug}' in {book} for {model}; call list_topics"
        raise KnowledgeError(msg)
    return doc


def load_method(root: Path, model: Model, slug: str) -> dict[str, Any]:  # noqa: ARG001
    """One method spec, as a flat file or a directory's spec.yaml.

    Methods live outside the per-model tree, so `model` does not pick the file;
    it stays in the signature to match the other loaders and because a caller
    holding a method almost always follows up with `model_section`. The v1 shelf
    is never resolved — a method without a v2 spec is not executable, and saying
    so is more useful than handing back prose.
    """
    methods = _cookbooks(root) / "methods"
    doc = _first(methods, methods / f"{slug}.yaml", methods / slug / "spec.yaml")
    if doc is None:
        msg = f"Method '{slug}' has no executable (v2) spec"
        raise KnowledgeError(msg)
    return doc


def load_country(root: Path, model: Model, iso2: str) -> dict[str, Any]:
    """A country's data-quality scorecard. The ISO2 code is case-insensitive."""
    code = iso2.upper()
    countries = _cookbooks(root) / model / "data_quality" / "countries"
    doc = _first(countries, countries / f"{code}.yaml")
    if doc is None:
        msg = f"No data quality card for {code} in {model}"
        raise KnowledgeError(msg)
    return doc


def model_section(doc: dict[str, Any], model: Model) -> dict[str, Any]:
    """The `models[]` entry for a model in a recipe or method card.

    Cards are written once for every model they apply to; a caller wants the one
    section that matches the network in front of it.
    """
    for entry in doc.get("models") or []:
        if isinstance(entry, dict) and entry.get("model") == model:
            return entry
    msg = f"{doc.get('id', 'This card')} has no {model} section"
    raise KnowledgeError(msg)


def _cookbooks(root: Path) -> Path:
    return root / "cookbooks"


def _first(base: Path, *paths: Path) -> dict[str, Any] | None:
    """The first path under `base` that parses as a YAML mapping, else None.

    Candidates are built by interpolating a slug, and slugs arrive as
    model-chosen tool arguments. Anything that lands outside `base` is a miss
    rather than a read.
    """
    for path in paths:
        if not _within(base, path):
            continue
        doc = _read(path)
        if doc is not None:
            return doc
    return None


def _within(base: Path, path: Path) -> bool:
    """True when path really sits inside base.

    Covers all three escapes a slug can attempt: `..` segments, an absolute
    slug (which makes pathlib's `/` discard the base outright), and a symlink
    pointing out of the tree. Resolving both sides settles the last two; `..`
    is rejected outright rather than resolved, since a card path that walks up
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

    The token travels as an environment-scoped `http.<host>.extraheader`, so it
    never enters a URL: not in git's argv, where `ps` would show it, and not in
    `.git/config`, which on a shared volume is readable by the sandbox the model
    writes code for. Only https github URLs get a header — a file:// URL (tests,
    a local mirror) needs none.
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

    git's own diagnostics are logged rather than raised — the assistant gets the
    fixed _FETCH_FAILED text — and are redacted on the way to the log, in case a
    remote it echoes back ever carries credentials.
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
