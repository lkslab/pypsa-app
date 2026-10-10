"""`load_backends_file` parsing and the `backends_file`/`backends_file_path`
settings that name the file it reads.
"""

import json
from pathlib import Path

import pytest

from pypsa_app.backend.services.runs.backends_file import (
    DEFAULT_REMOTE_ROOT,
    BackendsFileError,
    SlurmSshBackendSpec,
    load_backends_file,
)
from pypsa_app.backend.settings import Settings


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "backends.yaml"
    path.write_text(text)
    return path


# --- load_backends_file --------------------------------------------------


def test_missing_file_returns_empty_list(tmp_path: Path) -> None:
    assert load_backends_file(tmp_path / "does-not-exist.yaml") == []


def test_one_slurm_ssh_entry_parses_with_defaults_filled(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: hpc.example.com
            user: runner
            key_path: /keys/hpc
            known_hosts: /keys/known_hosts
            remote_root: /scratch/runner
        """,
    )

    specs = load_backends_file(path)

    assert specs == [
        SlurmSshBackendSpec(
            name="hpc-a",
            type="slurm-ssh",
            host="hpc.example.com",
            user="runner",
            key_path="/keys/hpc",
            known_hosts="/keys/known_hosts",
            remote_root="/scratch/runner",
            pixi_cache_dir=None,
            profile="slurm",
            snakemake_args=[],
            default=False,
        )
    ]


def test_one_entry_may_be_marked_default(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: hpc-a.example.com
          - name: hpc-b
            type: slurm-ssh
            host: hpc-b.example.com
            default: true
        """,
    )

    assert [spec.default for spec in load_backends_file(path)] == [False, True]


def test_two_default_entries_raise_naming_both(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: hpc-a.example.com
            default: true
          - name: hpc-b
            type: slurm-ssh
            host: hpc-b.example.com
            default: true
        """,
    )

    with pytest.raises(
        BackendsFileError, match="more than one entry marked default: hpc-a, hpc-b"
    ):
        load_backends_file(path)


def test_alias_only_entry_leaves_ssh_to_its_own_config(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: z3
            type: slurm-ssh
            host: z3
        """,
    )

    [spec] = load_backends_file(path)

    assert spec.user is None
    assert spec.key_path is None
    assert spec.known_hosts is None
    assert spec.config == {}
    assert spec.remote_root == DEFAULT_REMOTE_ROOT == "~/pypsa-app"
    assert spec.pixi_cache_dir is None


def test_unknown_type_raises(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: cluster-a
            type: kubernetes
        """,
    )

    with pytest.raises(BackendsFileError, match=r"'cluster-a'\) has unknown type"):
        load_backends_file(path)


def test_unknown_field_raises(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: cluster-a
            type: slurm-ssh
            host: hpc.example.com
            user: runner
            key_path: /keys/hpc
            known_hosts: /keys/known_hosts
            remote_root: /scratch/runner
            extra_field: nope
        """,
    )

    with pytest.raises(BackendsFileError):
        load_backends_file(path)


def test_removed_pull_exclude_field_is_rejected(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: cluster-a
            type: slurm-ssh
            host: hpc.example.com
            user: runner
            key_path: /keys/hpc
            known_hosts: /keys/known_hosts
            remote_root: /scratch/runner
            pull_exclude: ["results/tmp"]
        """,
    )

    with pytest.raises(BackendsFileError):
        load_backends_file(path)


def test_duplicate_name_raises(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: cluster-a
            type: slurm-ssh
            host: hpc-a.example.com
            user: runner
            key_path: /keys/hpc
            known_hosts: /keys/known_hosts
            remote_root: /scratch/runner
          - name: cluster-a
            type: slurm-ssh
            host: hpc-b.example.com
            user: runner
            key_path: /keys/hpc
            known_hosts: /keys/known_hosts
            remote_root: /scratch/runner
        """,
    )

    with pytest.raises(BackendsFileError, match="cluster-a"):
        load_backends_file(path)


def test_reserved_name_local_raises(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: local
            type: slurm-ssh
            host: hpc.example.com
            user: runner
            key_path: /keys/hpc
            known_hosts: /keys/known_hosts
            remote_root: /scratch/runner
        """,
    )

    with pytest.raises(BackendsFileError, match="local"):
        load_backends_file(path)


def test_non_mapping_document_raises(tmp_path: Path) -> None:
    path = write(tmp_path, "- just\n- a\n- list\n")

    with pytest.raises(BackendsFileError):
        load_backends_file(path)


def test_missing_backends_key_raises(tmp_path: Path) -> None:
    path = write(tmp_path, "other: 1\n")

    with pytest.raises(BackendsFileError):
        load_backends_file(path)


# --- SlurmSshBackendSpec env-reference expansion ----------------------------


def test_slurm_ssh_expands_env_references_in_every_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSH_HOST", "hpc.example.com")
    monkeypatch.setenv("SSH_USER", "runner")
    monkeypatch.setenv("SSH_KEY", "/keys/hpc")
    monkeypatch.setenv("SSH_KNOWN_HOSTS", "/keys/known_hosts")
    monkeypatch.setenv("SSH_ROOT", "/scratch/runner")
    monkeypatch.setenv("SSH_PROFILE", "cluster-profile")
    monkeypatch.setenv("SSH_ARG", "--cores=4")

    path = write(
        tmp_path,
        """
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: ${SSH_HOST}
            user: ${SSH_USER}
            key_path: ${SSH_KEY}
            known_hosts: ${SSH_KNOWN_HOSTS}
            remote_root: ${SSH_ROOT}
            profile: ${SSH_PROFILE}
            snakemake_args: ["${SSH_ARG}", "--jobs=8"]
        """,
    )

    (spec,) = load_backends_file(path)
    assert isinstance(spec, SlurmSshBackendSpec)
    assert spec.host == "hpc.example.com"
    assert spec.user == "runner"
    assert spec.key_path == "/keys/hpc"
    assert spec.known_hosts == "/keys/known_hosts"
    assert spec.remote_root == "/scratch/runner"
    assert spec.profile == "cluster-profile"
    assert spec.snakemake_args == ["--cores=4", "--jobs=8"]


def test_slurm_ssh_unset_env_reference_raises_naming_it(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: ${DOES_NOT_EXIST_VAR}
            user: runner
            key_path: /keys/hpc
            known_hosts: /keys/known_hosts
            remote_root: /scratch/runner
        """,
    )

    with pytest.raises(
        BackendsFileError,
        match="references unset environment variable DOES_NOT_EXIST_VAR",
    ):
        load_backends_file(path)


def test_slurm_ssh_expands_a_leading_tilde_in_the_key_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    path = write(
        tmp_path,
        """
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: hpc.example.com
            user: runner
            key_path: ~/.ssh/id_ed25519
            known_hosts: ~/.ssh/known_hosts_hpc
            remote_root: /scratch/runner
        """,
    )

    [spec] = load_backends_file(path)

    assert spec.key_path == f"{tmp_path}/home/.ssh/id_ed25519"
    assert spec.known_hosts == f"{tmp_path}/home/.ssh/known_hosts_hpc"


def test_slurm_ssh_accepts_tilde_rooted_remote_paths(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: hpc.example.com
            remote_root: ~/scratch/app
            pixi_cache_dir: ~/.cache/pixi
        """,
    )

    [spec] = load_backends_file(path)

    assert spec.remote_root == "~/scratch/app"
    assert spec.pixi_cache_dir == "~/.cache/pixi"


@pytest.mark.parametrize(
    ("field", "value"),
    [("remote_root", "scratch/app"), ("pixi_cache_dir", "cache")],
)
def test_slurm_ssh_refuses_a_relative_remote_path(
    tmp_path: Path, field: str, value: str
) -> None:
    path = write(
        tmp_path,
        f"""
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: hpc.example.com
            {field}: {value}
        """,
    )

    with pytest.raises(
        BackendsFileError, match=f"{field} must be an absolute path or start with ~/"
    ):
        load_backends_file(path)


def test_slurm_ssh_expands_env_references_in_pixi_cache_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCRATCH", "/scratch/runner")
    path = write(
        tmp_path,
        """
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: hpc.example.com
            pixi_cache_dir: ${SCRATCH}/.cache/pixi
        """,
    )

    [spec] = load_backends_file(path)

    assert spec.pixi_cache_dir == "/scratch/runner/.cache/pixi"


def test_slurm_ssh_unset_env_reference_in_pixi_cache_dir_raises(
    tmp_path: Path,
) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: hpc.example.com
            pixi_cache_dir: ${DOES_NOT_EXIST_VAR}/pixi
        """,
    )

    with pytest.raises(
        BackendsFileError,
        match="references unset environment variable DOES_NOT_EXIST_VAR",
    ):
        load_backends_file(path)


# --- settings --------------------------------------------------------------


def test_backends_file_setting_is_accepted_in_local_mode(tmp_path: Path) -> None:
    s = Settings(mode="local", backends_file=str(tmp_path / "backends.yaml"))
    assert s.backends_file == str(tmp_path / "backends.yaml")


def test_backends_file_path_defaults_under_data_dir(tmp_path: Path) -> None:
    s = Settings(data_dir=str(tmp_path))
    assert s.backends_file_path == tmp_path / "backends.yaml"


def test_backends_file_path_honours_explicit_value(tmp_path: Path) -> None:
    explicit = tmp_path / "elsewhere" / "custom.yaml"
    s = Settings(data_dir=str(tmp_path), backends_file=str(explicit))
    assert s.backends_file_path == explicit


@pytest.mark.parametrize("field", ["pixi_path", "partition", "account"])
def test_slurm_ssh_removed_fields_are_rejected(tmp_path: Path, field: str) -> None:
    path = write(
        tmp_path,
        f"""
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: h
            user: u
            key_path: /k
            known_hosts: /kh
            remote_root: /scratch
            {field}: x
        """,
    )

    with pytest.raises(Exception, match=field):
        load_backends_file(path)


@pytest.mark.parametrize(
    ("arg", "flag"),
    [
        ("--delete-all-output", "--delete-all-output"),
        ("${DENIED_ARG}", "--delete-all-output"),
        ("--touch", "--touch"),
        ("--cm", "--cleanup-metadata"),
    ],
)
def test_slurm_ssh_refuses_a_denied_snakemake_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arg: str, flag: str
) -> None:
    monkeypatch.setenv("DENIED_ARG", "--delete-all-output")
    path = write(
        tmp_path,
        f"""
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: hpc.example
            user: runner
            key_path: /keys/hpc
            known_hosts: /keys/known_hosts
            remote_root: /scratch/runner
            snakemake_args: ["{arg}"]
        """,
    )

    with pytest.raises(BackendsFileError, match=flag) as exc:
        load_backends_file(path)
    assert "hpc-a" in str(exc.value)


def test_slurm_ssh_keeps_reserved_snakemake_flags(tmp_path: Path) -> None:
    args = ["--workflow-profile", "profiles/hpc", "--executor", "slurm"]
    path = write(
        tmp_path,
        f"""
        backends:
          - name: hpc-a
            type: slurm-ssh
            host: hpc.example
            user: runner
            key_path: /keys/hpc
            known_hosts: /keys/known_hosts
            remote_root: /scratch/runner
            snakemake_args: {json.dumps(args)}
        """,
    )

    [spec] = load_backends_file(path)
    assert spec.snakemake_args == args
