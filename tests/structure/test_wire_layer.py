"""The wire schemas sit below the services: no heavy imports, plain helpers."""

import subprocess
import sys
import typing
from enum import Enum
from pathlib import Path

import pandas as pd
from pydantic import BaseModel

from pypsa_app.backend.main import create_app
from pypsa_app.backend.schemas.charts import Encoding
from pypsa_app.backend.services.charts.encoding import table_data
from pypsa_app.backend.settings import Settings
from tests.backend.test_app_wiring import build_authenticated
from tests.helpers.worker import IdleWorker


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


def test_table_data_nulls_nan_and_inf_and_writes_timestamps_as_iso() -> None:
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(
                ["2030-01-01T00:00", "2030-01-01T06:00", "2030-01-02T00:00"]
            ),
            "carrier": ["wind", "solar", "gas"],
            "value": [1.5, float("nan"), float("inf")],
        }
    )
    data = table_data(frame, Encoding(x="snapshot", series="carrier", time=True))
    assert data.kind == "table"
    assert data.columns == ["snapshot", "carrier", "value"]
    assert data.rows == [
        ["2030-01-01T00:00:00", "wind", 1.5],
        ["2030-01-01T06:00:00", "solar", None],
        ["2030-01-02T00:00:00", "gas", None],
    ]
    assert data.encoding.x == "snapshot"


_ORIGINS = (
    "pypsa_app.backend.schemas.",
    "pypsa_app.backend.models",
    "recordstats.vocabulary",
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
    local = create_app(Settings(mode="local"), worker_factory=IdleWorker)
    names = {
        name
        for app in (server, local)
        for name in app.openapi()["components"]["schemas"]
        if name not in {"HTTPValidationError", "ValidationError"}
        and not name.startswith("Body_")
    }
    loaded = _subclasses(BaseModel) | _subclasses(Enum)
    origins = {
        cls.__name__ for cls in loaded if cls.__module__.startswith(_ORIGINS)
    } | _alias_names()
    stray = sorted(name for name in names if name not in origins)
    assert not stray, f"components defined outside the wire layer: {stray}"
