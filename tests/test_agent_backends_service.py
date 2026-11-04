"""`add_backend`, the chat registration of a slurm-ssh backend from an ssh alias.

Driven over the slurm shim on `PATH`, a temporary data dir and the test
database: it asserts on the backends file, the rows and the
returned result, never on ssh flag order.
"""

import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import ComputeBackendRow, Project
from pypsa_app.backend.services.agent.backends import (
    add_backend,
)
from pypsa_app.backend.services.runs.backends_file import load_backends_file
from pypsa_app.backend.services.runs.compute import compute_backend_for
from pypsa_app.backend.services.runs.compute.adapter import ComputeAdapter
from pypsa_app.backend.settings import settings
from tests.helpers.settings import settings_override
from tests.helpers.users import editor_access
from tests.runner.slurm_shim import write_slurm_profile, write_slurm_shims

ACCESS = editor_access(Project(name="p"))


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(mode="local")


@pytest.fixture
def shim_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{directory}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    write_slurm_profile(tmp_path / "xdg")
    return directory


def _put_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prog: str, script: str
) -> None:
    directory = tmp_path / f"failing-{prog}"
    directory.mkdir()
    (directory / prog).write_text(script)
    (directory / prog).chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}:{os.environ['PATH']}")


def _rows(db: Session) -> dict[str, ComputeBackendRow]:
    return {r.name: r for r in db.scalars(select(ComputeBackendRow)).all()}


async def test_add_backend_writes_and_syncs(
    app: FastAPI, db: Session, shim_dir: Path
) -> None:
    result = await add_backend(db, ACCESS, alias="z3")

    assert result.name == "z3"
    assert result.entry == "- {name: z3, type: slurm-ssh, host: z3}"
    assert result.profile_found is True
    assert result.profile_hint is None
    assert (
        settings.backends_file_path.read_text()
        == "backends:\n- {name: z3, type: slurm-ssh, host: z3}\n"
    )
    (spec,) = load_backends_file(settings.backends_file_path)
    assert spec.host == "z3"
    row = _rows(db)["z3"]
    assert row.is_active is True
    assert isinstance(compute_backend_for(row), ComputeAdapter)


async def test_add_backend_keeps_comments_and_existing_entries(
    app: FastAPI, db: Session, shim_dir: Path
) -> None:
    before = (
        "# my clusters\nbackends:\n  # zecm at TU Berlin\n"
        "  - name: zecm\n    type: slurm-ssh\n    host: zecm\n"
    )
    settings.backends_file_path.write_text(before)

    await add_backend(db, ACCESS, alias="z3", remote_root="/scratch/me/pypsa-app")

    text = settings.backends_file_path.read_text()
    assert text.startswith(before)
    assert (
        text == before + "  - {name: z3, type: slurm-ssh, host: z3, "
        "remote_root: /scratch/me/pypsa-app}\n"
    )
    assert [s.name for s in load_backends_file(settings.backends_file_path)] == [
        "zecm",
        "z3",
    ]


async def test_add_backend_refuses_with_the_ssh_error_and_writes_nothing(
    app: FastAPI,
    db: Session,
    shim_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _put_failing(
        tmp_path,
        monkeypatch,
        "ssh",
        "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n",
    )

    with pytest.raises(UnprocessableError) as exc:
        await add_backend(db, ACCESS, alias="z3")

    assert (
        "ssh or sinfo on z3 failed: Host key verification failed." == exc.value.detail
    )
    assert not settings.backends_file_path.exists()
    assert _rows(db) == {}


async def test_add_backend_refuses_when_sinfo_fails(
    app: FastAPI,
    db: Session,
    shim_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _put_failing(
        tmp_path,
        monkeypatch,
        "sinfo",
        "#!/bin/bash\necho 'Unable to contact slurm controller' >&2\nexit 1\n",
    )

    with pytest.raises(UnprocessableError) as exc:
        await add_backend(db, ACCESS, alias="z3")

    assert (
        exc.value.detail
        == "ssh or sinfo on z3 failed: Unable to contact slurm controller"
    )
    assert not settings.backends_file_path.exists()


async def test_add_backend_maps_a_profile_probe_transport_failure_to_unavailable(
    app: FastAPI,
    db: Session,
    shim_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from runner.errors import TransportError
    from runner.transports.slurm_ssh import SlurmSshTransport

    async def _broken(self: SlurmSshTransport) -> None:
        msg = "profile probe failed"
        raise TransportError(msg)

    monkeypatch.setattr(SlurmSshTransport, "resolve_profile", _broken)

    with pytest.raises(UnavailableError, match="profile probe failed"):
        await add_backend(db, ACCESS, alias="z3")

    assert not settings.backends_file_path.exists()


@pytest.mark.parametrize("name", ["z3", "local"])
async def test_add_backend_refuses_an_existing_name(
    app: FastAPI, db: Session, shim_dir: Path, name: str
) -> None:
    before = "backends:\n- {name: z3, type: slurm-ssh, host: z3}\n"
    settings.backends_file_path.write_text(before)

    with pytest.raises(ConflictError) as exc:
        await add_backend(db, ACCESS, alias="other", name=name)

    assert repr(name) in exc.value.detail
    assert settings.backends_file_path.read_text() == before


async def test_add_backend_refuses_in_server_mode(
    app: FastAPI, db: Session, shim_dir: Path
) -> None:
    settings_override(mode="server")

    with pytest.raises(ForbiddenError):
        await add_backend(db, ACCESS, alias="z3")

    assert not (shim_dir / "calls.log").exists()
    assert not settings.backends_file_path.exists()


async def test_add_backend_reports_a_missing_profile_and_still_writes(
    app: FastAPI,
    db: Session,
    shim_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty-xdg"))

    result = await add_backend(db, ACCESS, alias="z3")

    assert result.profile_found is False
    assert result.profile_hint is not None
    assert "executor: slurm" in result.profile_hint
    assert "~/.config/snakemake/slurm/config.yaml" in result.profile_hint
    assert settings.backends_file_path.exists()


async def test_add_backend_name_defaults_to_the_alias_and_another_name_is_taken(
    app: FastAPI, db: Session, shim_dir: Path
) -> None:
    result = await add_backend(db, ACCESS, alias="z3", name="zib")

    assert result.name == "zib"
    assert result.entry == "- {name: zib, type: slurm-ssh, host: z3}"


async def test_add_backend_rejects_a_relative_remote_root(
    app: FastAPI, db: Session, shim_dir: Path
) -> None:
    with pytest.raises(UnprocessableError) as exc:
        await add_backend(db, ACCESS, alias="z3", remote_root="scratch/pypsa-app")

    assert "remote_root" in exc.value.detail
    assert not settings.backends_file_path.exists()


async def test_add_backend_refuses_a_file_it_cannot_append_to(
    app: FastAPI, db: Session, shim_dir: Path
) -> None:
    before = "backends: []\n"
    settings.backends_file_path.write_text(before)

    with pytest.raises(ConflictError) as exc:
        await add_backend(db, ACCESS, alias="z3")

    assert "backends.yaml could not take the new entry" in exc.value.detail
    assert settings.backends_file_path.read_text() == before
    assert list(settings.backends_file_path.parent.glob("*.tmp*")) == []


async def test_add_backend_refuses_a_malformed_file_without_its_path(
    app: FastAPI, db: Session, shim_dir: Path
) -> None:
    before = "backends:\n- {name: broken, type: nope}\n"
    settings.backends_file_path.write_text(before)

    with pytest.raises(ConflictError) as exc:
        await add_backend(db, ACCESS, alias="z3")

    assert str(settings.backends_file_path) not in exc.value.detail
    assert exc.value.detail.startswith("backends.yaml: ")
    assert settings.backends_file_path.read_text() == before


async def test_add_backend_treats_an_empty_remote_root_as_unset(
    app: FastAPI, db: Session, shim_dir: Path
) -> None:
    result = await add_backend(db, ACCESS, alias="z3", remote_root="")

    assert result.entry == "- {name: z3, type: slurm-ssh, host: z3}"
