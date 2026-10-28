"""The save_report tool description the model is sent."""

from pypsa_app.backend.agent.tools import core_toolset


def _description() -> str:
    return core_toolset.tools["save_report"].description or ""


def test_description_teaches_the_python_cell_fence() -> None:
    description = _description()
    assert "```{python}" in description
    assert "```python" in description
    assert "never paste output" in description


def test_description_keeps_the_updated_at_token() -> None:
    assert "updated_at" in _description()


def test_save_report_has_no_name_parameter() -> None:
    props = core_toolset.tools["save_report"].function_schema.json_schema["properties"]
    assert "name" not in props


def test_edit_report_description_teaches_snippets() -> None:
    description = core_toolset.tools["edit_report"].description or ""
    assert "read_report" in description
    assert "unique" in description
    assert "token" in description
    assert "empty" in description


def test_cell_guidance_names_the_network_path_on_both_write_tools() -> None:
    for name in ("save_report", "edit_report"):
        description = core_toolset.tools[name].description or ""
        assert 'pypsa.Network("<path>")' in description
        assert "networks[" not in description
