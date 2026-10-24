"""The git hardening runner owns: env form for local calls, prefix for transports."""

from __future__ import annotations

from runner.git import GIT_HARDENING, hardened_env, hardened_prefix


def test_hardened_env_appends_after_the_callers_entries() -> None:
    env = hardened_env(
        {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "a.b",
            "GIT_CONFIG_VALUE_0": "1",
            "GIT_CONFIG_KEY_1": "c.d",
            "GIT_CONFIG_VALUE_1": "2",
        }
    )

    assert env["GIT_CONFIG_COUNT"] == "5"
    assert (env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]) == ("a.b", "1")
    assert (env["GIT_CONFIG_KEY_1"], env["GIT_CONFIG_VALUE_1"]) == ("c.d", "2")
    for offset, (key, value) in enumerate(GIT_HARDENING):
        assert env[f"GIT_CONFIG_KEY_{2 + offset}"] == key
        assert env[f"GIT_CONFIG_VALUE_{2 + offset}"] == value


def test_hardened_env_on_an_empty_env_counts_three() -> None:
    env = hardened_env()

    assert env["GIT_CONFIG_COUNT"] == "3"
    assert env["GIT_CONFIG_KEY_2"] == "credential.helper"


def test_hardened_env_does_not_mutate_its_argument() -> None:
    original = {"X": "1"}

    hardened_env(original)

    assert original == {"X": "1"}


def test_hardened_prefix_names_every_key_and_quotes_the_empty_value() -> None:
    prefix = hardened_prefix()

    assert prefix.startswith("GIT_CONFIG_COUNT=3 ")
    for key, _ in GIT_HARDENING:
        assert key in prefix
    assert "GIT_CONFIG_VALUE_2=''" in prefix
