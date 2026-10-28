"""MountPolicy validation."""

import pytest
from pydantic import ValidationError

from runner.calls.policy import MountPolicy


@pytest.mark.parametrize("bad", ["rel/path", "/abs/../etc", "../x"])
def test_policy_rejects_relative_and_dotdot_paths(bad: str) -> None:
    with pytest.raises(ValidationError):
        MountPolicy(readonly_paths=[bad])  # type: ignore[arg-type]


def test_policy_accepts_absolute_paths() -> None:
    policy = MountPolicy(readonly_paths=["/a/b"])  # type: ignore[arg-type]

    assert policy.readonly_paths == ("/a/b",)


def test_policy_paths_are_immutable_tuples_coerced_from_wire_lists() -> None:
    policy = MountPolicy.model_validate({"readonly_paths": ["/a"]})

    assert isinstance(policy.readonly_paths, tuple)
    assert not hasattr(policy.readonly_paths, "append")


def test_policy_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        MountPolicy(nope=True)  # type: ignore[call-arg]


def test_writable_paths_is_an_extra_field() -> None:
    with pytest.raises(ValidationError):
        MountPolicy.model_validate({"writable_paths": ["/c"]})


def test_policy_is_frozen() -> None:
    with pytest.raises(ValidationError):
        MountPolicy().workdir_readonly = True  # type: ignore[misc]
