"""The route-thinness gate flags session work and sqlalchemy imports in routes."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_route_thinness.py"


def _run(*paths: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, paths)],
        capture_output=True,
        text=True,
        check=False,
    )


def _route(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "route.py"
    path.write_text(body)
    return path


def test_commit_in_route_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from sqlalchemy.orm import Session\n"
        "def handler(db: Session) -> None:\n"
        "    db.commit()\n",
    )
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:3: session-call" in result.stdout


def test_sqlalchemy_import_is_flagged(tmp_path: Path) -> None:
    path = _route(tmp_path, "from sqlalchemy import select\n")
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:1: sqlalchemy-import" in result.stdout


def test_get_in_helper_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from typing import Annotated\n"
        "from sqlalchemy.orm import Session\n"
        "async def handler(db: Session) -> None:\n"
        "    def helper(s: Annotated[Session, 1]) -> None:\n"
        "        s.get(object, 1)\n",
    )
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:5: session-call" in result.stdout


def test_passing_db_to_service_is_clean(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from sqlalchemy.orm import Session\n"
        "def handler(db: Session = Depends(get_db)) -> None:\n"
        "    service.do(db)\n",
    )
    result = _run(path)
    assert result.returncode == 0, result.stdout


def test_aliased_session_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from sqlalchemy.orm import Session\n"
        "def handler(db: Session) -> None:\n"
        "    s = db\n"
        "    s.commit()\n",
    )
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:4: session-call" in result.stdout


def test_uncalled_bound_method_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from sqlalchemy.orm import Session\n"
        "def handler(db: Session, items: list) -> None:\n"
        "    list(map(db.add, items))\n",
    )
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:3: session-call" in result.stdout


def test_lambda_parameter_shadows_session(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from sqlalchemy.orm import Session\n"
        "def handler(db: Session) -> None:\n"
        "    f = lambda db: db.thing\n",
    )
    result = _run(path)
    assert result.returncode == 0, result.stdout


_IMPORT = "from pypsa_app.backend.schemas.project import Schema, Params\n"


def test_schema_construction_is_flagged(tmp_path: Path) -> None:
    path = _route(tmp_path, _IMPORT + "def handler(x):\n    return Schema(x=1)\n")
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:3: schema-call" in result.stdout


def test_schema_model_validate_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path, _IMPORT + "def handler(row):\n    return Schema.model_validate(row)\n"
    )
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:3: schema-call" in result.stdout


def test_schema_call_through_a_module_alias_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "import pypsa_app.backend.schemas.runs as s\n"
        "def handler():\n"
        "    return s.RunOut()\n",
    )
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:3: schema-call" in result.stdout


def test_schema_call_through_the_schemas_package_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from pypsa_app.backend import schemas\n"
        "def handler():\n"
        "    return schemas.runs.RunOut()\n",
    )
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:3: schema-call" in result.stdout


def test_response_model_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "@router.get('/', response_model=X)\ndef handler():\n    return 1\n",
    )
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:1: response-model" in result.stdout


def test_schema_annotations_and_params_are_clean(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        _IMPORT
        + "from typing import Annotated\n"
        + "def handler(\n"
        + "    q: Annotated[Params, Query()], p: Params = Depends()\n"
        + ") -> Schema:\n"
        + "    return service.do(q)\n",
    )
    result = _run(path)
    assert result.returncode == 0, result.stdout


def test_schema_calls_under_debt_prefix_are_clean(tmp_path: Path) -> None:
    folder = tmp_path / "api" / "routes" / "agent" / "backchannel"
    folder.mkdir(parents=True)
    path = folder / "route.py"
    path.write_text(
        _IMPORT
        + "@router.get('/', response_model=X)\ndef h():\n    return Schema(x=1)\n"
    )
    result = _run(path)
    assert result.returncode == 0, result.stdout


def test_sqlalchemy_rules_apply_under_debt_prefix(tmp_path: Path) -> None:
    folder = tmp_path / "api" / "routes" / "agent" / "backchannel"
    folder.mkdir(parents=True)
    path = folder / "route.py"
    path.write_text("from sqlalchemy import select\n")
    assert _run(path).returncode == 1


def test_real_routes_tree_is_clean() -> None:
    result = _run()
    assert result.returncode == 0, result.stdout
