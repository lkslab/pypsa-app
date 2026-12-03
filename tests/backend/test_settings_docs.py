"""The generated .env.example boots the server mode it declares.

Functions are imported straight from tools.generate_settings_docs, the same
way tests/backend/test_regenerate_migration.py imports tools.regenerate_migration.
No subprocess, so a red assertion points at the generator, not a script exit
code.
"""

import ast
import os
import re
from pathlib import Path

import pytest

from pypsa_app.backend.settings import (
    DERIVED_DATABASE_URL,
    FIELD_EDITABLE,
    FIELD_SCOPES,
    Settings,
)
from runner.exechost.settings import ExecHostSettings, VmSettings
from tools.generate_settings_docs import generate_docs, generate_env

_ENV_VAR_RE = re.compile(r"^(?:# )?([A-Z_][A-Z0-9_]*)=", re.MULTILINE)


def _retired(name: str) -> bool:
    extra = Settings.model_fields[name].json_schema_extra or {}
    return "renamed_to" in extra


def _expected_env_keys() -> set[str]:
    """Every env var name the settings classes render, shared ones once."""
    keys = {name.upper() for name in Settings.model_fields if not _retired(name)}
    keys |= {
        "EXEC_RUNTIME" if name == "runtime" else f"EXEC_HOST_{name.upper()}"
        for name in ExecHostSettings.model_fields
    }
    keys |= {f"VM_{name.upper()}" for name in VmSettings.model_fields}
    return keys


def test_generated_env_boots_the_server_mode_it_declares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A developer's shell may already export any of these case-insensitively
    # (Settings has case_sensitive=False), and real env outranks _env_file, so
    # scrub them here to make the constructed Settings reflect only the generated file.
    for key in list(os.environ):
        if key.lower() in Settings.model_fields:
            monkeypatch.delenv(key)

    env_path = tmp_path / ".env.example"
    env_path.write_text(generate_env())

    settings = Settings(_env_file=env_path)

    assert settings.mode == "server"
    assert settings.database_url.startswith("postgresql")


def test_every_settings_field_appears_exactly_once_in_generate_env() -> None:
    """Every settings class renders each field exactly once."""
    env_text = generate_env()
    matches = _ENV_VAR_RE.findall(env_text)
    counts = {name: matches.count(name) for name in set(matches)}

    for key in _expected_env_keys():
        assert counts.get(key) == 1, f"{key} should appear once in generate_env()"


def test_no_sentinel_in_generated_output() -> None:
    assert DERIVED_DATABASE_URL not in generate_env()
    assert DERIVED_DATABASE_URL not in generate_docs()


def test_every_field_sits_under_its_category_heading() -> None:
    """The class's `# Heading` comments follow the per-field `category` extra."""
    import pypsa_app.backend.settings as settings_module

    source_path = Path(settings_module.__file__)
    source = source_path.read_text()
    tree = ast.parse(source)
    class_node = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Settings"
    )
    field_lines = {
        n.target.id: n.lineno
        for n in class_node.body
        if isinstance(n, ast.AnnAssign)
        and isinstance(n.target, ast.Name)
        and n.target.id in Settings.model_fields
        and not _retired(n.target.id)
    }
    categories = {
        (f.json_schema_extra or {}).get("category")
        for f in Settings.model_fields.values()
    }
    categories.discard(None)

    headings: list[tuple[int, str]] = []
    for lineno, line in enumerate(source.splitlines(), start=1):
        match = re.fullmatch(r"    # (.+)", line)
        if match and match.group(1) in categories:
            headings.append((lineno, match.group(1)))

    assert {h for _, h in headings} == categories, "every category needs a heading"

    for name, lineno in field_lines.items():
        category = (Settings.model_fields[name].json_schema_extra or {}).get("category")
        above = [h for ln, h in headings if ln < lineno]
        assert above, f"{name} has no heading above it"
        assert above[-1] == category, f"{name}: under {above[-1]!r}, not {category!r}"


def test_generated_output_carries_the_worker_section() -> None:
    env_text = generate_env()
    docs_text = generate_docs()
    for key in (
        "WORKER_KINDS",
        "WORKER_RUNS",
        "WORKER_TASKS",
        "WORKER_TURNS",
    ):
        assert f"{key}=" in env_text
        assert f"`{key}`" in docs_text
    assert "Worker" in docs_text
    assert "WORKER_CONCURRENCY" not in env_text


def test_docs_mode_column_matches_field_scopes() -> None:
    rows = {}
    for line in generate_docs().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("| `") and len(cells) == 5:
            rows[cells[0].strip("`")] = cells[3]
    for name, scope in FIELD_SCOPES.items():
        if _retired(name):
            assert name.upper() not in rows
            continue
        assert rows.get(name.upper()) == scope, name


def test_docs_editable_column_matches_field_editable() -> None:
    rows = {}
    for line in generate_docs().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("| `") and len(cells) == 5:
            rows[cells[0].strip("`")] = cells[4]
    for name, editable in FIELD_EDITABLE.items():
        if _retired(name):
            assert name.upper() not in rows
            continue
        assert rows.get(name.upper()) == editable, name


def test_committed_docs_match_the_generator() -> None:
    committed = Path(__file__).parents[2] / "docs" / "configuration.md"
    assert committed.read_text() == generate_docs()
