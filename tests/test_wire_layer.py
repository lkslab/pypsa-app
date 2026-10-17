"""The wire schemas sit below the services: no heavy imports, plain helpers."""

import subprocess
import sys

import pandas as pd
import pytest
from pydantic import ValidationError

from pypsa_app.backend.schemas.statistics import StatisticsRequest
from pypsa_app.backend.services.charts.spec import chart_data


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
