"""Bundle checks a type system cannot express: rungs and the trigger chain."""

from collections.abc import Collection
from uuid import UUID

from pypsa_app.backend.schemas.study import CONFIG_RUNGS, Bundle, Verdict


def check_cross_field(bundle: Bundle, *, prior_run_ids: Collection[UUID]) -> Verdict:
    """Rung per change, and the trigger against the study's earlier runs."""
    verdict = Verdict(checker="bundle")
    for index, change in enumerate(bundle.changes):
        rung = change.justified_by.rung
        if rung not in CONFIG_RUNGS:
            verdict.fail(
                "rung-not-config",
                f"changes/{index}: a config change cannot be justified by "
                f"{rung} (allowed: {list(CONFIG_RUNGS)})",
            )

    trigger = bundle.trigger
    if prior_run_ids and trigger is None:
        verdict.fail(
            "trigger-missing",
            "the study has submitted runs: name the prior run this one follows "
            "in a trigger",
        )
    elif trigger is not None and not prior_run_ids:
        verdict.fail(
            "trigger-unexpected",
            "the study has no submitted run yet: the first bundle carries no trigger",
        )
    elif trigger is not None and trigger.prior_run_id not in prior_run_ids:
        verdict.fail(
            "trigger-run-unknown",
            f"trigger names run {trigger.prior_run_id}, which is not a run of "
            "this study",
        )
    return verdict
