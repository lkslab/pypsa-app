"""Path validation answers the API with a status and the worker with a message.

It used to raise HTTPException from the service layer. Routes were fine; the
task worker, which loads networks through the same call, turned it into
"An unexpected error occurred" and lost the reason.
"""

import asyncio
from pathlib import Path

import pytest
from fastapi import FastAPI  # noqa: TC002

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.utils.errors import sanitize_task_error
from pypsa_app.backend.utils.validation import InvalidPathError, validate_path


def test_path_outside_the_data_dir_is_refused(tmp_path: Path) -> None:
    with pytest.raises(InvalidPathError) as raised:
        validate_path(Path("/etc/passwd"), base_dir=tmp_path)

    assert raised.value.status_code == 403


def test_missing_file_inside_the_data_dir_is_a_404(tmp_path: Path) -> None:
    with pytest.raises(InvalidPathError) as raised:
        validate_path(tmp_path / "gone.nc", base_dir=tmp_path, must_exist=True)

    assert raised.value.status_code == 404


def test_a_symlink_pointing_outside_is_refused(tmp_path: Path) -> None:
    """resolve() follows symlinks, so an in-tree link cannot smuggle /etc in."""
    base = tmp_path / "base"
    base.mkdir()
    link = base / "innocent.nc"
    link.symlink_to("/etc/hostname")

    with pytest.raises(InvalidPathError) as raised:
        validate_path(link, base_dir=base)

    assert raised.value.status_code == 403


def test_a_dotdot_escape_is_refused(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()

    with pytest.raises(InvalidPathError) as raised:
        validate_path(base / ".." / "outside.nc", base_dir=base)

    assert raised.value.status_code == 403


def test_a_real_file_passes_through(tmp_path: Path) -> None:
    path = tmp_path / "here.nc"
    path.write_bytes(b"x")

    assert validate_path(path, base_dir=tmp_path, must_exist=True) == path.resolve()


def test_local_mode_admits_a_path_outside_the_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A registered network file lives where the user keeps it, not in data_dir."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path / "data"))
    outside = tmp_path / "elsewhere" / "study.nc"
    outside.parent.mkdir()
    outside.write_bytes(b"x")

    assert validate_path(outside, must_exist=True) == outside.resolve()


def test_server_mode_still_contains_the_default_to_the_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path / "data"))

    with pytest.raises(InvalidPathError) as raised:
        validate_path(tmp_path / "elsewhere" / "study.nc")

    assert raised.value.status_code == 403


@pytest.mark.parametrize(
    ("status_code", "detail"),
    [
        (403, "Access denied: Path outside allowed directory"),
        (404, "File not found: x"),
    ],
    ids=["denied", "missing"],
)
def test_the_worker_reports_the_reason(status_code: int, detail: str) -> None:
    """Not "A file system error occurred", which is what an OSError would give."""
    assert sanitize_task_error(InvalidPathError(status_code, detail)) == detail


def test_the_real_app_translates_it_to_the_carried_status() -> None:
    """create_app must register the DomainError handler InvalidPathError uses."""
    from pypsa_app.backend.errors import DomainError
    from pypsa_app.backend.main import create_app
    from pypsa_app.backend.settings import Settings

    app: FastAPI = create_app(Settings())
    assert DomainError in app.exception_handlers

    # Called directly rather than through a test route: when the SPA is built
    # into the package its catch-all answers every unclaimed path, so a route
    # added after create_app can never be reached. That ordering is deliberate.
    handler = app.exception_handlers[DomainError]
    response = asyncio.run(
        handler(None, InvalidPathError(403, "Access denied: Path outside"))
    )

    assert response.status_code == 403
    assert b"Path outside" in response.body
