"""The one gate behind `write_bundle`, `check_study` and `submit_bundle`.

Parses the study's draft once, resolves the profile once, loads what the pure
checks take (schema, default config, consumer index, card resolver) and merges
the bundle, config-static, citation and pre-bundle specs verdicts.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import ValidationError

from agent_contract import knowledge
from pypsa_app.backend.schemas.study import Bundle, Verdict
from pypsa_app.backend.services.projects.workflow import effective_profile
from pypsa_app.backend.services.study.bundle import check_bundle
from pypsa_app.backend.services.study.checks.config_static import grep_consumers
from pypsa_app.backend.services.study.lifecycle import prior_run_ids
from pypsa_app.backend.services.study.specs import check_specs
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workflows.config import first_present
from pypsa_app.backend.workflows.profile import GENERIC_CONFIG, resolve_workflow

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from agent_contract.knowledge import CarrierSection, Model
    from pypsa_app.backend.models import Project, Study
    from pypsa_app.backend.workflows.profile import ConfigLayout, WorkflowProfile


@dataclass(frozen=True)
class Gated:
    """The parsed draft, the profile it was checked under and the merged verdict."""

    bundle: Bundle | None
    profile: WorkflowProfile | None
    verdict: Verdict


@dataclass
class KnowledgeCards:
    """Carrier cards of one knowledge model, read from the knowledge checkout."""

    root: Path
    model: Model
    workflow_sha: str | None

    def carrier(self, book: str, card: str) -> CarrierSection:
        """The carrier's section for the model, raising `KnowledgeError`."""
        carrier = knowledge.load_carrier(self.root, card, book)  # type: ignore[arg-type]
        return carrier.section(self.model)


def _load_default_config(
    model_root: Path, layout: ConfigLayout, *, profiled: bool, verdict: Verdict
) -> dict[str, Any] | None:
    """The workflow's key-existence source: the first present default config.

    Without a profile, the first present installed config stands in when no
    default exists.
    """
    candidates = layout.defaults if profiled else (*layout.defaults, *layout.installed)
    rel = first_present(model_root, candidates)
    if rel is not None:
        try:
            doc = yaml.safe_load((model_root / rel).read_text())
        except yaml.YAMLError as e:
            verdict.fail("config-default-unparseable", f"{rel}: {e}")
            return None
        if not isinstance(doc, dict):
            verdict.warn(
                "config-default-shape",
                f"{rel}: top level is not a mapping -- key checks skipped",
            )
            return None
        return doc
    if profiled:
        verdict.warn(
            "config-default-missing",
            "no default config in the workflow checkout -- is it checked out?",
        )
    else:
        verdict.warn(
            "config-default-missing",
            "no default config in this workflow -- config keys not checked",
        )
    return None


def _load_default_schema(
    model_root: Path, layout: ConfigLayout, verdict: Verdict
) -> dict[str, Any] | None:
    """The workflow's config JSON schema, None when none is declared, absent
    or unreadable.

    An absent declared one records `schema-skip`, an unreadable one fails
    `schema-unparseable`.
    """
    rel = layout.schema_file
    if rel is None:
        return None
    candidate = model_root / rel
    if not candidate.is_file():
        verdict.skip(
            "schema-skip",
            f"no {rel} in the model checkout -- keys "
            "checked against the default config instead",
        )
        return None
    try:
        doc = json.loads(candidate.read_text())
    except (OSError, ValueError) as e:
        verdict.fail("schema-unparseable", f"{rel}: {e}")
        return None
    if not isinstance(doc, dict):
        verdict.fail("schema-unparseable", f"{rel}: top level is not an object")
        return None
    return doc


def _parse(draft: Any) -> tuple[Bundle | None, Verdict]:
    """The draft as a `Bundle`, else the verdict saying why not."""
    verdict = Verdict(checker="bundle")
    if draft is None:
        verdict.fail("bundle-missing", "no bundle written yet: call write_bundle")
        return None, verdict
    try:
        return Bundle.model_validate(draft), verdict
    except ValidationError as e:
        for error in e.errors():
            where = "/".join(str(part) for part in error["loc"]) or "bundle"
            verdict.fail("schema", f"{where}: {error['msg']}")
        return None, verdict


def gate(db: Session, study: Study, project: Project) -> Gated:
    """Every check a draft must pass before it can be submitted. Writes nothing."""
    bundle, verdict = _parse(study.bundle)
    profile = effective_profile(project)
    if bundle is None:
        return Gated(None, profile, verdict)

    model_id = resolve_workflow(project.workflow_url).model_id
    if model_id is not None and model_id != bundle.model:
        verdict.fail(
            "model-mismatch",
            f"bundle model '{bundle.model}' but the project's workflow is '{model_id}'",
        )

    model_root = project_dir(project)
    layout = profile.config if profile is not None else GENERIC_CONFIG
    default_cfg = _load_default_config(
        model_root, layout, profiled=profile is not None, verdict=verdict
    )
    schema = _load_default_schema(model_root, layout, verdict)
    consumers = partial(grep_consumers, model_root) if model_root.is_dir() else None
    cards = None
    if (
        profile is not None
        and profile.knowledge_model is not None
        and knowledge.is_available(settings.knowledge_path)
    ):
        cards = KnowledgeCards(
            settings.knowledge_path, profile.knowledge_model, project.workflow_sha
        )

    specs = study.specs or {}
    verdict.merge(
        check_bundle(
            bundle,
            prior_run_ids=prior_run_ids(db, study.id),
            schema=schema,
            default_cfg=default_cfg,
            consumers=consumers,
            settled={key: entry["value"] for key, entry in specs.items()},
            cards=cards,
        )
    )
    verdict.merge(check_specs(specs, "pre-bundle", profile))
    return Gated(bundle, profile, verdict)


__all__ = ["Gated", "KnowledgeCards", "gate"]
