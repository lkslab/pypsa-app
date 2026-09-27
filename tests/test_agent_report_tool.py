"""The save_report tool description the model is sent."""

from agent.tools import core_toolset


def _description() -> str:
    return core_toolset.tools["save_report"].description or ""


def test_description_teaches_the_python_cell_fence() -> None:
    description = _description()
    assert "```{python}" in description
    assert "```python" in description
    assert "never paste output" in description


def test_description_keeps_the_updated_at_token() -> None:
    assert "updated_at" in _description()
