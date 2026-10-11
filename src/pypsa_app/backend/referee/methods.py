"""Method cards' own execution entries, the layer the fold applies under a
bundle's changes.

A method card's model section carries an `execution` list. Its `config`
entries (a dotted key and a value) are what the method needs set, and the
fold applies them so the consultant never transcribes a card. A `payload`
entry names a pre-tested asset tree, `payload/<model>/` beside the card
(or beside the card `source` names, when several methods share one), shaped
as a `config.yaml` fragment (one top-level key), `new/rules/*.smk` and
optional `new/scripts/*.py`; a tree still shipping `edits/` is stale.
`invocation` entries are notes for a reader. `code` and `data` entries are
prose instructions no harness can apply, so a method carrying one is not
executable here until the card ships the change as a payload.

Pure over a knowledge root: bundle in, the derived changes plus a Verdict
out. Findings are client-facing and path-free.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from agent_contract.knowledge import KnowledgeError, load_method, locate_method
from pypsa_app.backend.referee.bundle import (
    Bundle,
    ConfigChange,
    ConfigPayload,
    Justification,
    is_run_key,
)
from pypsa_app.backend.referee.citations import METHODS_BOOK, check_anchor
from pypsa_app.backend.referee.verdict import Verdict

if TYPE_CHECKING:
    from pathlib import Path

    from agent_contract.knowledge import Model

# Execution kinds a card may carry that nothing here can apply: prose
# instructions for a human, shipped as a payload once they are meant to run.
_NOT_EXECUTABLE = frozenset({"code", "data"})

PAYLOAD_DIR = "payload"


@dataclass(frozen=True)
class PayloadSpec:
    """One cited method's payload tree for the bundle's model."""

    method: str
    # The method whose card directory ships the tree, `method` itself unless
    # the entry names a `source`.
    source: str
    payload_dir: Path


def _entry_change(method: str, entry: dict[str, Any]) -> ConfigChange:
    return ConfigChange(
        kind="config",
        payload=ConfigPayload(key=str(entry["key"]), value=entry.get("value")),
        justified_by=Justification(book=METHODS_BOOK, card=method, rung="L1"),
    )


def _entries(section: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in section.get("execution") or [] if isinstance(e, dict)]


def method_config_changes(
    bundle: Bundle, knowledge_root: Path, workflow_sha: str | None = None
) -> tuple[list[tuple[str, ConfigChange]], Verdict]:
    """The config changes `bundle.methods` bring with them, addressed
    `methods/<id>/<idx>`, plus the verdict on whether each method runs here."""
    verdict = Verdict(checker="methods")
    changes: list[tuple[str, ConfigChange]] = []
    for method in bundle.methods:
        try:
            card = load_method(knowledge_root, method)
            # Python mode, never JSON: a year-keyed value (`{2030: 0.25}`)
            # must keep its int keys, or the folded config carries '2030'
            # beside the default's 2030 and Snakemake's cache hashing dies
            # sorting int against str. The bundle's model is any workflow
            # string; section() itself refuses one no card covers.
            section = card.section(cast("Model", bundle.model)).model_dump()
        except KnowledgeError as e:
            verdict.fail("citation-unresolvable", f"methods/{method}: {e}")
            continue
        check_anchor(
            f"methods/{method}", f"method '{method}'", section, workflow_sha, verdict
        )

        blocked = sorted(
            {
                str(entry.get("kind"))
                for entry in _entries(section)
                if entry.get("kind") in _NOT_EXECUTABLE
            }
        )
        if blocked:
            verdict.fail(
                "method-not-executable",
                f"method '{method}' carries a {' and '.join(blocked)} entry on "
                f"{bundle.model}, a prose instruction nothing here can apply; "
                "the card has to ship it as a payload",
            )
            continue

        count = 0
        for idx, entry in enumerate(_entries(section)):
            if entry.get("kind") != "config":
                continue
            addr = f"methods/{method}/{idx}"
            key = str(entry.get("key") or "")
            if not key:
                verdict.fail(
                    "method-entry-shape", f"{addr}: a config entry names no key"
                )
                continue
            if is_run_key(key):
                verdict.fail(
                    "run-key-reserved",
                    f"{addr}: '{key}' is set by the harness for the "
                    "submission, never by a method",
                )
                continue
            changes.append((addr, _entry_change(method, entry)))
            count += 1
        payloads = sum(
            1 for entry in _entries(section) if entry.get("kind") == "payload"
        )
        suffix = " and a payload" if payloads else ""
        verdict.ok(
            "method-ok", f"method '{method}' brings {count} config change(s){suffix}"
        )
    return changes, verdict


def _within(base: Path, path: Path) -> bool:
    """True when path really sits inside base (no `..`, no symlink out)."""
    if ".." in path.parts:
        return False
    try:
        return path.resolve().is_relative_to(base.resolve())
    except OSError:
        return False


def method_payload_specs(
    bundle: Bundle, knowledge_root: Path
) -> tuple[list[PayloadSpec], Verdict]:
    """The payload trees `bundle.methods` bring with them, one per `payload`
    entry, deduplicated by tree, in method order. A method whose card or
    section does not resolve is reported by `method_config_changes`; here
    it is skipped silently so the finding appears once."""
    verdict = Verdict(checker="methods")
    specs: list[PayloadSpec] = []
    seen: set[Path] = set()
    for method in bundle.methods:
        try:
            card = load_method(knowledge_root, method)
            section = card.section(cast("Model", bundle.model)).model_dump()
        except KnowledgeError:
            continue
        for idx, entry in enumerate(_entries(section)):
            if entry.get("kind") != "payload":
                continue
            addr = f"methods/{method}/{idx}"
            source = str(entry.get("source") or method)
            try:
                _doc, card_path = locate_method(knowledge_root, source)
            except KnowledgeError as e:
                verdict.fail("payload-missing", f"{addr}: {e}")
                continue
            payload_dir = card_path.parent / PAYLOAD_DIR / bundle.model
            if not _within(knowledge_root / "methods", payload_dir):
                verdict.fail(
                    "payload-missing",
                    f"{addr}: payload source '{source}' is not a card",
                )
                continue
            if not payload_dir.is_dir():
                verdict.fail(
                    "payload-missing",
                    f"{addr}: method '{source}' ships no payload tree for "
                    f"{bundle.model}; the method is not executable here",
                )
                continue
            if (payload_dir / "edits").is_dir():
                verdict.fail(
                    "payload-stale-format",
                    f"{addr}: method '{source}' payload for {bundle.model} still "
                    "ships edits/; the card has to reshape it to config.yaml "
                    "plus new/rules",
                )
                continue
            missing = [
                name
                for name, ok in (
                    ("config.yaml", (payload_dir / "config.yaml").is_file()),
                    ("new/rules", (payload_dir / "new" / "rules").is_dir()),
                )
                if not ok
            ]
            if missing:
                verdict.fail(
                    "payload-missing",
                    f"{addr}: method '{source}' payload for {bundle.model} "
                    f"lacks {' and '.join(missing)}; the method is not "
                    "executable here",
                )
                continue
            resolved = payload_dir.resolve()
            if resolved in seen:
                verdict.ok(
                    "payload-shared",
                    f"{addr}: shares the '{source}' payload, applied once",
                )
                continue
            seen.add(resolved)
            specs.append(
                PayloadSpec(method=method, source=source, payload_dir=payload_dir)
            )
    return specs, verdict
