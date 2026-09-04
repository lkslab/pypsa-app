"""Shared citation resolver: the one sanctioned backend->agent import.

Lifted verbatim out of config_static.py so retrieval and every post-run
checker resolve a bundle's `justified_by` through the same code. A citation
names a book, a recipe (or method) slug, and a rung; resolving it means
loading the card via agent.knowledge and checking that rung against the
recipe's boundary ladder for the bundle's model. Every failure and warning
lands on the caller's Verdict, never raised past this module.
"""

from pathlib import Path
from typing import Any, get_args

from agent.knowledge import (
    KnowledgeError,
    RecipeBook,
    load_method,
    load_recipe,
    model_section,
)
from pypsa_app.backend.referee.bundle import Justification, ModelName
from pypsa_app.backend.referee.verdict import Verdict

RECIPE_BOOKS: tuple[RecipeBook, ...] = get_args(RecipeBook)
METHODS_BOOK = "methods"


def knowledge_available(knowledge_root: Path | None) -> bool:
    """A fetched checkout, distinguishable from `None` or a not-yet-fetched
    root without shelling out to git ourselves."""
    return knowledge_root is not None and (knowledge_root / "cookbooks").is_dir()


def resolve_recipe_section(
    addr: str,
    jb: Justification,
    model: ModelName,
    knowledge_root: Path,
    verdict: Verdict,
) -> dict[str, Any] | None:
    """find_recipe, a thin wrapper over load_recipe + model_section, plus the
    boundary-ladder half of zygon's citation_check (the kind-rung matrix half
    is already enforced bundle-wide by bundle.py's kind-rung-mismatch check).
    """
    if jb.book not in RECIPE_BOOKS:
        verdict.fail(
            "book-not-citable",
            f"{addr}: book {jb.book!r} is not a recipe book (citable: "
            f"{list(RECIPE_BOOKS)}) -- cite a card-named recipe",
        )
        return None
    try:
        recipe = load_recipe(knowledge_root, model, jb.book, jb.recipe)
        section = model_section(recipe, model)
    except KnowledgeError as e:
        verdict.fail("citation-unresolvable", f"{addr}: {e}")
        return None

    ladder = {entry.get("rung") for entry in section.get("boundary") or []}
    if not ladder:
        verdict.warn(
            "ladder-missing",
            f"{addr}: recipe '{jb.recipe}' carries no boundary ladder for "
            f"{model} -- rung {jb.rung} is unverifiable",
        )
    elif jb.rung not in ladder:
        verdict.fail(
            "rung-not-on-ladder",
            f"{addr}: cites {jb.rung} but the recipe's boundary ladder for "
            f"{model} only has {sorted(r for r in ladder if r)}",
        )
    return section


def resolve_method_section(
    addr: str,
    jb: Justification,
    model: ModelName,
    knowledge_root: Path,
    verdict: Verdict,
) -> dict[str, Any] | None:
    """A method_payload's citation, resolved via load_method + model_section."""
    if jb.book != METHODS_BOOK:
        verdict.fail(
            "book-not-citable",
            f"{addr}: a method_payload change must cite the "
            f"{METHODS_BOOK!r} book, got {jb.book!r}",
        )
        return None
    try:
        method = load_method(knowledge_root, model, jb.recipe)
        return model_section(method, model)
    except KnowledgeError as e:
        verdict.fail("citation-unresolvable", f"{addr}: {e}")
        return None
