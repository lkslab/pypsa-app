"""The workdir service's directory answers."""

import pytest

from pypsa_app.backend.services.projects.file_state import FileState
from pypsa_app.backend.services.projects.files import FillingFileError
from pypsa_app.backend.services.projects.workdir import _directory_error


def test_directory_progress_counts_each_fill_once() -> None:
    states = [
        FileState(f"d/{n}", "filling", fill_id="f1", bytes_done=3, bytes_total=10)
        for n in "abc"
    ]
    states.append(
        FileState("d/z", "filling", fill_id="f2", bytes_done=1, bytes_total=5)
    )

    with pytest.raises(FillingFileError) as exc:
        _directory_error("d", states)

    state = exc.value.file_state
    assert (state.bytes_done, state.bytes_total) == (4, 15)
