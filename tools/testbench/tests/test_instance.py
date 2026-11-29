"""Tests for launching an app instance and fingerprinting the checkout."""

from __future__ import annotations

import sqlite3
import subprocess
import textwrap
from typing import TYPE_CHECKING

import pytest

from testbench.config import BenchConfig
from testbench.evals.instance import (
    AppFingerprint,
    AppInstance,
    app_fingerprint,
    free_port,
    set_wal,
    sqlite_path,
)

if TYPE_CHECKING:
    from pathlib import Path


def _git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "init",
        ],
        check=True,
    )
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_fingerprint_reads_sha_revision_knowledge_and_static(tmp_path: Path) -> None:
    sha = _git_repo(tmp_path)
    versions = tmp_path / "src/pypsa_app/backend/alembic/versions"
    versions.mkdir(parents=True)
    (versions / "__init__.py").write_text("")
    (versions / "0035_initial_schema.py").write_text("# rev\n")
    knowledge_sha = _git_repo(tmp_path / "src/pypsa_app/knowledge")
    static = tmp_path / "src/pypsa_app/backend/static/app"
    static.mkdir(parents=True)
    (static / "index.html").write_text("<html></html>")

    fingerprint = app_fingerprint(tmp_path)

    assert fingerprint.sha == sha
    assert fingerprint.dirty is False
    assert fingerprint.alembic_revision == "0035_initial_schema"
    assert fingerprint.knowledge_sha == knowledge_sha
    assert fingerprint.static_built is True


def test_fingerprint_of_a_bare_directory_is_all_unknown(tmp_path: Path) -> None:
    fingerprint = app_fingerprint(tmp_path)
    assert fingerprint.sha is None
    assert fingerprint.alembic_revision is None
    assert fingerprint.knowledge_sha is None
    assert fingerprint.static_built is False


def test_boots_data_dir_of_compares_alembic_revisions_only() -> None:
    old = AppFingerprint(
        sha="a",
        dirty=False,
        alembic_revision="0035",
        knowledge_sha=None,
        static_built=True,
    )
    same = old.model_copy(update={"sha": "b", "dirty": True})
    bumped = old.model_copy(update={"alembic_revision": "0036"})
    assert same.boots_data_dir_of(old) is True
    assert bumped.boots_data_dir_of(old) is False


def test_free_port_is_a_high_port() -> None:
    port = free_port()
    assert 1024 < port < 65536


def test_set_wal_switches_the_journal_mode(tmp_path: Path) -> None:
    db = sqlite_path(tmp_path)
    sqlite3.connect(db).close()
    assert set_wal(db) == "wal"
    with sqlite3.connect(db) as con:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def _fake_app(tmp_path: Path) -> Path:
    """A stand-in for `pypsa-app`: records its argv and env, then serves
    `/api/v1/version/` on the port it was given until killed."""
    script = tmp_path / "fake_app.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import json, os, sys
            from http.server import BaseHTTPRequestHandler, HTTPServer
            args = sys.argv[1:]
            port = int(args[args.index("--port") + 1])
            with open({str(tmp_path / "launch.out")!r}, "w") as fh:
                env = os.environ.get
                record = {{"argv": args, "data_dir": env("DATA_DIR"),
                          "run_concurrency": env("RUN_CONCURRENCY"),
                          "cwd": os.getcwd()}}
                fh.write(json.dumps(record))
            class H(BaseHTTPRequestHandler):
                def do_GET(self):
                    body = json.dumps({{"agent": "ready", "agent_models": []}}).encode()
                    ok = self.path.startswith("/api/v1/version")
                    self.send_response(200 if ok else 404)
                    self.send_header("content-type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                def log_message(self, *a): pass
            HTTPServer(("127.0.0.1", port), H).serve_forever()
            """
        )
    )
    return script


async def test_launch_waits_for_the_version_route_and_stops_the_child(
    tmp_path: Path,
) -> None:
    import json

    script = _fake_app(tmp_path)
    config = BenchConfig(app_command=f"python3 {script}", app_repo=tmp_path)
    port = free_port()
    data_dir = tmp_path / "batch" / "app"

    instance = AppInstance.launch(
        config,
        data_dir=data_dir,
        port=port,
        log_path=tmp_path / "batch" / "app.log",
        run_concurrency=2,
    )
    try:
        body = await instance.wait_ready(10.0, interval=0.05)
    finally:
        code = instance.stop()

    assert body["agent"] == "ready"
    assert instance.port == port
    assert instance.base_url == f"http://127.0.0.1:{port}"
    assert code is not None
    assert instance.alive is False
    launch = json.loads((tmp_path / "launch.out").read_text())
    assert launch["argv"] == [
        "--port",
        str(port),
        "--data-dir",
        str(data_dir),
        "--no-browser",
    ]
    assert launch["data_dir"] == str(data_dir)
    assert launch["run_concurrency"] == "2"
    assert launch["cwd"] == str(tmp_path)
    assert data_dir.is_dir()


async def test_wait_ready_reports_an_early_exit_with_the_log_path(
    tmp_path: Path,
) -> None:
    script = tmp_path / "dies.sh"
    script.write_text("#!/bin/sh\necho boom >&2\nexit 7\n")
    script.chmod(0o755)
    config = BenchConfig(app_command=str(script), app_repo=tmp_path)
    instance = AppInstance.launch(
        config, data_dir=tmp_path / "d", port=free_port(), log_path=tmp_path / "app.log"
    )
    with pytest.raises(RuntimeError, match="exited with code 7"):
        await instance.wait_ready(5.0, interval=0.05)
    instance.stop()
    assert "boom" in (tmp_path / "app.log").read_text()


async def test_wait_ready_times_out_when_nothing_listens(tmp_path: Path) -> None:
    script = tmp_path / "sleeps.sh"
    script.write_text("#!/bin/sh\nsleep 30\n")
    script.chmod(0o755)
    config = BenchConfig(app_command=str(script), app_repo=tmp_path)
    instance = AppInstance.launch(
        config, data_dir=tmp_path / "d", port=free_port(), log_path=tmp_path / "app.log"
    )
    try:
        with pytest.raises(TimeoutError, match="not ready after"):
            await instance.wait_ready(0.2, interval=0.05)
    finally:
        instance.stop()
    assert instance.alive is False


async def test_console_launch_serves_beside_the_app_with_the_shared_store(
    tmp_path: Path,
) -> None:
    from testbench.evals.instance import ConsoleInstance

    config = BenchConfig(sim_api_key="k", sim_model="sim-x", results_dir=tmp_path)
    port = free_port()
    console = ConsoleInstance.launch(
        config,
        port=port,
        data_dir=tmp_path / "data",
        app_url="http://127.0.0.1:1",
        log_path=tmp_path / "b" / "console.log",
    )
    try:
        await console.wait_ready(30.0)
        import httpx

        async with httpx.AsyncClient(base_url=console.base_url) as http:
            response = await http.get("/api/sessions")
    finally:
        code = console.stop()

    assert response.status_code == 200
    assert console.port == port
    assert (tmp_path / "data" / "spans.sqlite").exists()
    assert code is not None
    assert console.alive is False


def test_app_launch_passes_the_otel_endpoint_through(tmp_path: Path) -> None:
    import json

    script = tmp_path / "env_app.sh"
    out = tmp_path / "env.out"
    script.write_text(f'#!/bin/sh\necho "$OTEL_EXPORTER_OTLP_ENDPOINT" > "{out}"\n')
    script.chmod(0o755)
    config = BenchConfig(app_command=str(script), app_repo=tmp_path)
    instance = AppInstance.launch(
        config,
        data_dir=tmp_path / "d",
        port=free_port(),
        log_path=tmp_path / "app.log",
        otel_endpoint="http://127.0.0.1:4318",
    )
    instance.process.wait(timeout=10)
    assert out.read_text().strip() == "http://127.0.0.1:4318"
    assert json.dumps({"ok": True})  # keeps the import used


def _launch_env(tmp_path: Path, config: BenchConfig) -> dict[str, str]:
    script = tmp_path / "dump_env.sh"
    out = tmp_path / "dump.out"
    script.write_text(f'#!/bin/sh\nenv > "{out}"\n')
    script.chmod(0o755)
    config = config.model_copy(
        update={"app_command": str(script), "app_repo": tmp_path}
    )
    instance = AppInstance.launch(
        config,
        data_dir=tmp_path / "d",
        port=free_port(),
        log_path=tmp_path / "app.log",
        otel_endpoint="http://127.0.0.1:4318",
    )
    instance.process.wait(timeout=10)
    return dict(
        line.split("=", 1) for line in out.read_text().splitlines() if "=" in line
    )


def test_app_launch_sets_telemetry_level_salt_and_token_header(tmp_path: Path) -> None:
    env = _launch_env(
        tmp_path, BenchConfig(instance_salt="my-salt", receiver_token="s3cret")
    )
    assert env["TELEMETRY_LEVEL"] == "content"
    assert env["TELEMETRY_SALT"] == "my-salt"
    assert env["OTEL_EXPORTER_OTLP_HEADERS"] == "Authorization=Bearer%20s3cret"


def test_app_launch_defaults_salt_and_omits_headers_without_token(
    tmp_path: Path,
) -> None:
    env = _launch_env(tmp_path, BenchConfig())
    assert env["TELEMETRY_SALT"] == "testbench-local"
    assert "OTEL_EXPORTER_OTLP_HEADERS" not in env
