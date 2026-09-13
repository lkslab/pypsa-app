"""Method cards' own config entries, the layer the fold applies under a
bundle's changes.

A method card's model section carries an `execution` list. Its `config`
entries (a dotted key and a value) are what the method needs set, and the
fold applies them so the consultant never transcribes a card. `invocation`
entries are notes for a reader. `payload`, `code` and `data` entries need a
change to the workflow checkout that this deployment does not apply, so a
method carrying one is not executable here and the bundle gate says so.

Pure over a knowledge root: bundle in, the derived changes plus a Verdict
out. Findings are client-facing and path-free.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent.knowledge import KnowledgeError, load_method, model_section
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

_NOT_EXECUTABLE = frozenset({"payload", "code", "data"})


def _entry_change(method: str, entry: dict[str, Any]) -> ConfigChange:
    return ConfigChange(
        kind="config",
        payload=ConfigPayload(key=str(entry["key"]), value=entry.get("value")),
        justified_by=Justification(book=METHODS_BOOK, card=method, rung="L1"),
    )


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
            section = model_section(card, bundle.model)
        except KnowledgeError as e:
            verdict.fail("citation-unresolvable", f"methods/{method}: {e}")
            continue
        check_anchor(
            f"methods/{method}", f"method '{method}'", section, workflow_sha, verdict
        )

        blocked = sorted(
            {
                str(entry.get("kind"))
                for entry in section.get("execution") or []
                if isinstance(entry, dict) and entry.get("kind") in _NOT_EXECUTABLE
            }
        )
        if blocked:
            verdict.fail(
                "method-not-executable",
                f"method '{method}' needs a {' and '.join(blocked)} change on "
                f"{bundle.model}, which this deployment cannot apply",
            )
            continue

        count = 0
        for idx, entry in enumerate(section.get("execution") or []):
            if not isinstance(entry, dict) or entry.get("kind") != "config":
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
        verdict.ok("method-ok", f"method '{method}' brings {count} config change(s)")
    return changes, verdict
