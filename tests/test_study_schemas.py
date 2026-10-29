"""The study wire shapes: strict models, one write per key, the verdict family."""

import typing
import uuid
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from pypsa_app.backend.models import RunJobCauseClass
from pypsa_app.backend.schemas import study
from pypsa_app.backend.schemas.study import (
    CONFIG_RUNGS,
    Bundle,
    ConfigChange,
    Finding,
    Trigger,
    Verdict,
    VerifyNetwork,
)
from pypsa_app.backend.workflows.profile import VerifyStage

JUSTIFIED = {"book": "specs", "card": "countries", "rung": "L0"}
ANCHOR = {"ref": "abc", "date": "2026-01-01"}


def _change(key: str = "a.b", **extra: Any) -> dict[str, Any]:
    return {"key": key, "value": 1, "justified_by": JUSTIFIED, **extra}


def _bundle(*changes: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "model": "pypsa-eur",
        "version_anchor": ANCHOR,
        "changes": list(changes),
        **extra,
    }


def test_a_code_kind_is_a_schema_error_naming_config() -> None:
    with pytest.raises(ValidationError) as err:
        Bundle.model_validate(_bundle(_change(kind="code")))

    assert "'config'" in str(err.value)


def test_a_config_change_defaults_its_kind() -> None:
    assert ConfigChange.model_validate(_change()).kind == "config"


def test_a_duplicate_key_is_a_validation_error() -> None:
    with pytest.raises(
        ValidationError, match=r"duplicate change for key 'a\.b'"
    ) as err:
        Bundle.model_validate(_bundle(_change("a.b"), _change("c"), _change("a.b")))

    assert "one write per key, there is no fold" in str(err.value)


def test_a_bundle_needs_at_least_one_change() -> None:
    with pytest.raises(ValidationError):
        Bundle.model_validate(_bundle())


def test_an_unknown_top_level_key_is_refused() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        Bundle.model_validate(_bundle(_change(), iterations=[]))


def test_an_empty_change_key_is_refused() -> None:
    with pytest.raises(ValidationError):
        Bundle.model_validate(_bundle(_change("")))


def test_a_trigger_names_its_prior_run() -> None:
    prior = uuid.uuid4()

    bundle = Bundle.model_validate(
        _bundle(
            _change(),
            trigger={"kind": "refinement", "prior_run_id": str(prior)},
        )
    )

    assert bundle.trigger == Trigger(kind="refinement", prior_run_id=prior)
    assert bundle.trigger is not None
    assert bundle.trigger.observed == ""


def test_a_trigger_kind_is_refinement_or_sensitivity() -> None:
    with pytest.raises(ValidationError):
        Trigger.model_validate({"kind": "initial", "prior_run_id": str(uuid.uuid4())})


def test_the_bundle_round_trips_through_json() -> None:
    bundle = Bundle.model_validate(_bundle(_change(old_value=0)))

    assert Bundle.model_validate_json(bundle.model_dump_json()) == bundle


def test_verify_network_stage_admits_exactly_the_profile_stages() -> None:
    members = set(typing.get_args(VerifyStage))
    stage = VerifyNetwork.model_fields["stage"].annotation

    assert set(typing.get_args(stage)) == members
    for member in members:
        assert VerifyNetwork(stage=member, path="x").stage == member
    with pytest.raises(ValidationError):
        VerifyNetwork.model_validate({"stage": "bogus", "path": "x"})


def test_config_rungs_are_the_first_two() -> None:
    assert CONFIG_RUNGS == ("L0", "L1")


def test_the_cause_vocabulary_is_the_models_enum() -> None:
    assert study.RunJobCauseClass is RunJobCauseClass
    assert "RunJobCauseClass" in study.__all__


def test_every_study_model_refuses_undeclared_keys() -> None:
    models = [
        obj
        for obj in vars(study).values()
        if isinstance(obj, type)
        and issubclass(obj, BaseModel)
        and obj.__module__ == study.__name__
    ]

    assert models
    for model in models:
        assert model.model_config.get("extra") == "forbid", model.__name__


# --- the verdict family -----------------------------------------------------------


def test_verdict_collects_findings_and_reports_failure() -> None:
    verdict = Verdict(checker="x")
    verdict.ok("a", "fine")
    verdict.warn("b", "hmm")
    verdict.skip("c", "n/a")
    assert verdict.failed is False

    verdict.fail("d", "bad")

    assert verdict.failed is True
    assert [f.level for f in verdict.findings] == ["pass", "warn", "skip", "fail"]


def test_fail_lines_lists_failures_then_a_summary() -> None:
    verdict = Verdict(checker="specs")
    verdict.ok("a", "fine")
    verdict.fail("d", "bad")
    verdict.fail("e", "worse")

    assert verdict.fail_lines().splitlines() == [
        "[FAIL] d: bad",
        "[FAIL] e: worse",
        "-- specs: 1 pass, 0 warn, 2 fail, 0 skip",
    ]


def test_merge_keeps_the_receivers_checker_name() -> None:
    first = Verdict(checker="bundle")
    other = Verdict(checker="citations")
    other.fail("x", "y")

    first.merge(other)

    assert first.checker == "bundle"
    assert first.failed is True


def test_a_finding_refuses_an_unknown_level() -> None:
    with pytest.raises(ValidationError):
        Finding.model_validate({"level": "boom", "code": "c", "msg": "m"})
