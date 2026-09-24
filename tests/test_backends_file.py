"""`load_backends_file` parsing and the `backends_file`/`backends_file_path`
settings that name the file it reads.
"""

from pathlib import Path

import pytest

from pypsa_app.backend.services.runs.backends_file import (
    BackendsFileError,
    LauncherBackendSpec,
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


def test_one_launcher_entry_parses(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: cluster-a
            type: launcher
            url: http://sd-a:8000
        """,
    )

    specs = load_backends_file(path)

    assert specs == [
        LauncherBackendSpec(name="cluster-a", type="launcher", url="http://sd-a:8000")
    ]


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
            pixi_path="pixi",
            snakemake_args=[],
            partition=None,
            account=None,
            pull_exclude=[],
        )
    ]


def test_unknown_type_raises(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: cluster-a
            type: kubernetes
        """,
    )

    with pytest.raises(BackendsFileError, match="cluster-a"):
        load_backends_file(path)


def test_unknown_field_raises(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: cluster-a
            type: launcher
            url: http://sd-a:8000
            extra_field: nope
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
            type: launcher
            url: http://sd-a:8000
          - name: cluster-a
            type: launcher
            url: http://sd-b:8000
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
            type: launcher
            url: http://sd-a:8000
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


def test_launcher_url_must_be_http_or_https(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        backends:
          - name: cluster-a
            type: launcher
            url: ftp://sd-a:8000
        """,
    )

    with pytest.raises(BackendsFileError):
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
