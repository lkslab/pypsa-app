"""MountPolicy validation and the unsafe-process path checks."""

import re

import pytest
from pydantic import ValidationError

from runner.percall.executor import WriteRefusedError as ExecutorWriteRefusedError
from runner.percall.policy import (
    MountPolicy,
    WriteRefusedError,
    check_stage,
    check_write_path,
)


@pytest.mark.parametrize("field", ["readonly_paths", "writable_paths"])
@pytest.mark.parametrize("bad", ["rel/path", "/abs/../etc", "../x"])
def test_policy_rejects_relative_and_dotdot_paths(field: str, bad: str) -> None:
    with pytest.raises(ValidationError):
        MountPolicy(**{field: [bad]})


def test_policy_accepts_absolute_paths() -> None:
    policy = MountPolicy(readonly_paths=["/a/b"], writable_paths=["/c"])

    assert policy.readonly_paths == ("/a/b",)
    assert policy.writable_paths == ("/c",)


def test_policy_paths_are_immutable_tuples_coerced_from_wire_lists() -> None:
    policy = MountPolicy.model_validate({"readonly_paths": ["/a"]})

    assert isinstance(policy.readonly_paths, tuple)
    assert not hasattr(policy.readonly_paths, "append")


def test_write_refused_error_is_re_exported_by_the_executor() -> None:
    assert ExecutorWriteRefusedError is WriteRefusedError


def test_policy_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        MountPolicy(nope=True)  # type: ignore[call-arg]


@pytest.mark.parametrize("rel", [".git/x", ".pypsa-app/x", ".git"])
def test_check_write_path_always_refuses_git_and_app_dir(rel: str) -> None:
    with pytest.raises(WriteRefusedError, match=rel):
        check_write_path(MountPolicy(), rel)


def test_check_write_path_allows_ordinary_paths_when_writable() -> None:
    check_write_path(MountPolicy(), "src/x")


def test_check_write_path_under_readonly_refuses_all_but_live_dirs() -> None:
    policy = MountPolicy(workdir_readonly=True)

    with pytest.raises(WriteRefusedError, match="src/x"):
        check_write_path(policy, "src/x")
    check_write_path(policy, ".snakemake/x")
    with pytest.raises(WriteRefusedError, match=r"only \.snakemake is writable"):
        check_write_path(policy, ".pixi/x")


def test_check_stage_refuses_paths_outside_the_app_dir() -> None:
    with pytest.raises(WriteRefusedError, match=r"src/stage\.py"):
        check_stage({"src/stage.py": "x"})


def test_check_stage_allows_app_dir_and_none() -> None:
    check_stage({".pypsa-app/.stage-1.py": "x"})
    check_stage(None)


@pytest.mark.parametrize(
    "rel", ["/etc/x", "src/../.git/hooks/pre-commit", "../x", ".snakemake/../notes.md"]
)
def test_check_write_path_refuses_absolute_and_dotdot(rel: str) -> None:
    with pytest.raises(WriteRefusedError, match=re.escape(rel)):
        check_write_path(MountPolicy(), rel)
    with pytest.raises(WriteRefusedError):
        check_write_path(MountPolicy(workdir_readonly=True), rel)


@pytest.mark.parametrize("rel", ["/etc/x", ".pypsa-app/../src/x"])
def test_check_stage_refuses_absolute_and_dotdot(rel: str) -> None:
    with pytest.raises(WriteRefusedError):
        check_stage({rel: "x"})


def test_policy_is_frozen() -> None:
    with pytest.raises(ValidationError):
        MountPolicy().workdir_readonly = True  # type: ignore[misc]
