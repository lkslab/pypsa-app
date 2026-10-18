"""The wire schemas sit below the services: no heavy imports, plain helpers."""

import subprocess
import sys
import typing
from enum import Enum
from pathlib import Path

import pandas as pd
import pytest
from pydantic import BaseModel, ValidationError

from pypsa_app.backend.main import create_app
from pypsa_app.backend.schemas.statistics import StatisticsRequest
from pypsa_app.backend.services.charts.spec import chart_data
from pypsa_app.backend.settings import Settings
from tests.test_app_wiring import build_authenticated


def test_agent_and_chart_schemas_import_neither_pandas_nor_pypsa() -> None:
    code = (
        "import sys, pypsa_app.backend.schemas.agent, "
        "pypsa_app.backend.schemas.charts; "
        "assert not {'pandas','pypsa'} & set(sys.modules)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_chart_data_nulls_nan_and_inf_and_keeps_strings() -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["wind", "solar", "gas"],
            "value": [1.5, float("nan"), float("inf")],
        }
    )
    data = chart_data(frame)
    assert data.columns == ["carrier", "value"]
    assert data.rows == [["wind", 1.5], ["solar", None], ["gas", None]]


def test_statistics_request_requires_project_id() -> None:
    body = {"networks": ["a.nc"], "query": {"metric": "capex"}}
    with pytest.raises(ValidationError, match="project_id"):
        StatisticsRequest.model_validate(body)


_ORIGINS = (
    "pypsa_app.backend.schemas.",
    "pypsa_app.backend.models",
    "recordstats.vocabulary",
    "pypsa_app.backend.referee.verdict",
)


def _subclasses(base: type) -> set[type]:
    seen: set[type] = set()
    todo = [base]
    while todo:
        for sub in todo.pop().__subclasses__():
            if sub not in seen:
                seen.add(sub)
                todo.append(sub)
    return seen


def _alias_names() -> set[str]:
    """Names of PEP 695 ``type X = ...`` aliases defined in wire-layer modules."""
    return {
        obj.__name__
        for mod_name, mod in list(sys.modules.items())
        if mod is not None and mod_name.startswith(_ORIGINS)
        for obj in vars(mod).values()
        if isinstance(obj, typing.TypeAliasType) and obj.__module__ == mod_name
    }


def test_every_openapi_component_originates_in_the_wire_layer(
    tmp_path: Path,
) -> None:
    backends = tmp_path / "backends.yaml"
    backends.write_text(
        "backends:\n"
        "  - name: cluster\n"
        "    type: slurm-ssh\n"
        "    host: cluster.invalid\n"
        "    user: runner\n"
        "    key_path: /keys/id_ed25519\n"
        "    known_hosts: /keys/known_hosts\n"
        "    remote_root: /scratch/pypsa-app\n"
    )
    server = build_authenticated(
        oidc_issuer_url="https://idp.example.com",
        oidc_client_id="client",
        oidc_client_secret="secret",
        backends_file=str(backends),
    )
    local = create_app(Settings(mode="local"))
    names = {
        name
        for app in (server, local)
        for name in app.openapi()["components"]["schemas"]
        if name not in {"HTTPValidationError", "ValidationError"}
        and not name.startswith("Body_")
    }
    loaded = _subclasses(BaseModel) | _subclasses(Enum)
    origins = {
        cls.__name__
        for cls in loaded
        if cls.__module__.startswith(_ORIGINS)
    } | _alias_names()
    stray = sorted(name for name in names if name not in origins)
    assert not stray, f"components defined outside the wire layer: {stray}"
