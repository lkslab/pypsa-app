"""The network-asserts check: did the folded bundle's cited interventions
demonstrably land in the network?

Ported from zygon's referee/check_network.py over an explicit network path
and knowledge root, instead of a CLI. For every distinct citation
(book, card, rung) among the folded bundle's changes, this resolves the
cited carrier section through referee.citations and evaluates the asserts
whose `variant` sits on the cited rung's boundary-ladder variants and whose
`stage` (when set) matches the given stage. Each `check` expression is
evaluated with `n` (the network), `np`, and `pd` in scope. Truthy passes,
falsy fails with the card's note, and a raise counts as a failure too.
This checks presence and sign only, a failing assert means the change did
not land, never that the result is bad.

Not ported: the CLI/--json surface, `--iteration`/`--folded` change
selection (the caller always folds first), and the fixture-network build
scripts.
"""

from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

from agent_contract.knowledge import CARRIER_BOOKS, Model
from pypsa_app.backend.referee.bundle import Bundle, Change, Rung, fold
from pypsa_app.backend.referee.citations import (
    knowledge_available,
    resolve_carrier_section,
)
from pypsa_app.backend.referee.verdict import Verdict

NetworkStage = Literal["prepared", "solved"]

CitationKey = tuple[str, str, Rung]


@dataclass
class _Context:
    """Everything a per-citation check needs, besides the citation itself."""

    model: Model
    stage: NetworkStage
    knowledge_root: Path
    scope: dict[str, Any]


def _applicable_asserts(
    section: dict[str, Any], rung: Rung, stage: NetworkStage
) -> list[dict[str, Any]]:
    """Asserts whose boundary variant sits on the cited rung. The bundle
    cites a rung, not a variant, so the ladder is the join. Ported verbatim
    from zygon's check_network.applicable_asserts."""
    variants_on_rung = {
        entry.get("variant")
        for entry in section.get("boundary") or []
        if entry.get("rung") == rung
    }
    out = []
    for a in section.get("asserts") or []:
        if a.get("variant") not in variants_on_rung:
            continue
        if a.get("stage") and a["stage"] != stage:
            continue
        out.append(a)
    return out


def import_pypsa_stack(
    verdict: Verdict,
) -> tuple[ModuleType, ModuleType, ModuleType] | None:
    """pypsa/numpy/pandas, imported lazily since referee modules otherwise
    carry no heavy dependency. A missing modelling env is a FAIL, not a
    crash."""
    try:
        import numpy as np  # noqa: PLC0415
        import pandas as pd  # noqa: PLC0415
        import pypsa  # noqa: PLC0415
    except ImportError as e:
        verdict.fail(
            "env",
            f"pypsa import failed ({e}) -- run with the modelling env installed",
        )
        return None
    return pypsa, np, pd


def _evaluate_asserts(
    asserts: list[dict[str, Any]], label: str, scope: dict[str, Any], verdict: Verdict
) -> None:
    for a in asserts:
        variant_label = f"{label} [{a.get('variant')}]"
        check = a.get("check", "")
        try:
            # card-authored, provenance-checked content, trusted
            result = eval(check, {"__builtins__": {}}, scope)  # noqa: S307
        except Exception as e:  # noqa: BLE001 recorded in the verdict, not logged
            verdict.fail(
                "assert-error",
                f"{variant_label}: check raised {type(e).__name__}: {e} -- "
                f"expression: {check}",
            )
            continue
        if result:
            verdict.ok("assert-pass", f"{variant_label}: holds")
        else:
            note = a.get("note", "the change did not land in the network")
            verdict.fail(
                "assert-failed",
                f"{variant_label}: {note} -- expression: {check}",
            )


def _check_citation(
    addr: str,
    change: Change,
    rung: Rung,
    label: str,
    ctx: _Context,
    verdict: Verdict,
) -> None:
    section = resolve_carrier_section(
        f"{addr} ({label})", change.justified_by, ctx.model, ctx.knowledge_root, verdict
    )
    if section is None:
        return

    if not section.get("asserts"):
        verdict.skip("no-asserts", f"{label}: carrier card carries no asserts yet")
        return

    applicable = _applicable_asserts(section, rung, ctx.stage)
    if not applicable:
        verdict.skip(
            "no-matching-asserts",
            f"{label}: no asserts on rung {rung} for stage {ctx.stage!r}",
        )
        return

    _evaluate_asserts(applicable, label, ctx.scope, verdict)


def _load_network(record_path: Path | None, verdict: Verdict) -> object | None:
    """Open the record as a network, or record why it cannot be and return None."""
    if record_path is None or not record_path.is_dir():
        verdict.fail("network-missing", "the network has no current record")
        return None
    # Lazy: the kernel pulls in the whole record stack, and the referee
    # otherwise stays import-light.
    from pypsa_app.backend.kernel.record import (  # noqa: PLC0415
        RecordBuildError,
        build_network,
    )
    from recordstats.errors import RecordReadError  # noqa: PLC0415

    try:
        return build_network(record_path)
    except (RecordBuildError, RecordReadError) as e:
        verdict.fail("network-unreadable", e.detail)
        return None


def check_network_asserts(
    bundle: Bundle,
    record_path: Path | None,
    stage: NetworkStage,
    knowledge_root: Path | None,
    knowledge_model: Model | None,
) -> Verdict:
    """Evaluate the folded bundle's cited carrier asserts against a network.
    Pure: bundle + current record path + roots in, verdict out. A `None`
    record is a network with no current record."""
    verdict = Verdict(checker="network-asserts")
    changes = fold(bundle)
    if not changes:
        verdict.skip("no-changes", "no changes in scope")
        return verdict

    if knowledge_model is None:
        verdict.skip(
            "citation-skip",
            "asserts not checked -- no knowledge base covers this workflow",
        )
        return verdict

    if knowledge_root is None or not knowledge_available(knowledge_root):
        verdict.skip(
            "citation-skip", "asserts not checked -- knowledge base unavailable"
        )
        return verdict

    modules = import_pypsa_stack(verdict)
    if modules is None:
        return verdict
    _, np, pd = modules

    n = _load_network(record_path, verdict)
    if n is None:
        return verdict
    ctx = _Context(
        model=knowledge_model,
        stage=stage,
        knowledge_root=knowledge_root,
        scope={"n": n, "np": np, "pd": pd},
    )

    # One asserts run per distinct carrier citation, not per change. Only
    # carrier cards carry asserts: a study-frame change cites the specs and
    # a method-driven change cites a method card, neither of which asserts
    # anything about the network.
    cited: dict[CitationKey, tuple[str, Change]] = {}
    for addr, change in changes:
        jb = change.justified_by
        if jb.book not in CARRIER_BOOKS:
            verdict.skip(
                "not-a-carrier-citation",
                f"{addr}: {jb.book}/{jb.card} carries no network asserts",
            )
            continue
        cited.setdefault((jb.book, jb.card, jb.rung), (addr, change))

    for (book, card, rung), (addr, change) in sorted(
        cited.items(), key=lambda kv: kv[0]
    ):
        _check_citation(addr, change, rung, f"{book}/{card}", ctx, verdict)

    return verdict
