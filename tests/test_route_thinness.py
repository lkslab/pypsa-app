"""The route-thinness gate flags session work and sqlalchemy imports in routes."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_route_thinness.py"


def _run(*paths: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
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
    assert f"{path}:3:" in result.stdout


def test_sqlalchemy_import_is_flagged(tmp_path: Path) -> None:
    path = _route(tmp_path, "from sqlalchemy import select\n")
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:1:" in result.stdout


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
    assert f"{path}:5:" in result.stdout


def test_passing_db_to_service_is_clean(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from sqlalchemy.orm import Session\n"
        "def handler(db: Session = Depends(get_db)) -> None:\n"
        "    service.do(db)\n",
    )
    result = _run(path)
    assert result.returncode == 0, result.stdout


def test_real_routes_tree_is_clean() -> None:
    result = _run()
    assert result.returncode == 0, result.stdout
