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


def test_real_routes_tree_is_clean() -> None:
    result = _run()
    assert result.returncode == 0, result.stdout
