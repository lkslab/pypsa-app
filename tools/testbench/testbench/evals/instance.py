"""Launching a local-mode pypsa-app for a batch, and fingerprinting the checkout.

`testbench evals run --launch` boots one instance per batch on its own data dir
(`results/<batch>/app`), so the batch's sessions, figures, reports and
networks live in one place the app can be booted on again later
(`testbench evals browse`). The fingerprint pins what build produced them: a
data dir refuses to boot on a build whose alembic revision differs, and
`browse` reads the pin to say so instead of failing at boot.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import socket
import sqlite3
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Self

import httpx
from pydantic import BaseModel

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.config import BenchConfig

_TERMINATE_TIMEOUT_S = 15.0
_ALEMBIC_VERSIONS = "src/pypsa_app/backend/alembic/versions"
_STATIC_INDEX = "src/pypsa_app/backend/static/app/index.html"
_DB_FILE = "pypsa-app.db"


class AppFingerprint(BaseModel):
    """What build of the app a batch ran against."""

    sha: str | None
    dirty: bool
    alembic_revision: str | None
    static_built: bool

    def boots_data_dir_of(self, other: AppFingerprint) -> bool:
        """Whether a data dir `other` produced boots on this build: the app
        refuses when the alembic revision differs."""
        return self.alembic_revision == other.alembic_revision


def _git(repo: Path, *args: str) -> str | None:
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argv over a path we own
            ["git", "-C", str(repo), *args],  # noqa: S607 - git from PATH by design
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def app_fingerprint(app_repo: Path) -> AppFingerprint:
    """Read the checkout's sha, dirtiness, alembic revision
    and whether the frontend bundle is built."""
    sha = _git(app_repo, "rev-parse", "HEAD")
    porcelain = _git(app_repo, "status", "--porcelain", "--untracked-files=no")
    versions = app_repo / _ALEMBIC_VERSIONS
    revision: str | None = None
    if versions.is_dir():
        files = sorted(p.stem for p in versions.glob("*.py") if p.stem != "__init__")
        revision = files[-1] if files else None
    return AppFingerprint(
        sha=sha,
        dirty=bool(porcelain),
        alembic_revision=revision,
        static_built=(app_repo / _STATIC_INDEX).is_file(),
    )


def free_port() -> int:
    """A port the OS reports free right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def sqlite_path(data_dir: Path) -> Path:
    """Where local mode keeps its database under a data dir."""
    return data_dir / _DB_FILE


def set_wal(db_path: Path) -> str:
    """Switch the data dir's SQLite file to WAL journaling (persistent on the
    file), so a batch's concurrent sessions queue on writes less; returns
    the journal mode in effect."""
    connection = sqlite3.connect(db_path, timeout=30)
    try:
        row = connection.execute("PRAGMA journal_mode=WAL").fetchone()
    finally:
        connection.close()
    return str(row[0]) if row else "unknown"


class AssistantSettings(BaseModel):
    """A provider connection and model list, as another data dir configured it."""

    base_url: str
    api_key: str
    models: list[str]


# The app's own runtime-setting keys and model table.
_BASE_URL_FIELD = "agent_llm_base_url"
_API_KEY_FIELD = "agent_llm_api_key"
_KEY_LEGACY_MODELS = "agent_llm_models"
# A data dir with no base URL override runs on the app's env default.
_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


def _decode(raw: object) -> object:
    try:
        return json.loads(str(raw))
    except ValueError:
        return None


def read_assistant_settings(data_dir: Path) -> AssistantSettings | None:
    """The assistant connection another app data dir holds, read from its
    SQLite file read-only (it may be served by a running instance), or None
    when there is no such file or no connection in it.

    An instance-wide `runtime_settings` row wins over the system user's own
    `user_settings` row. Its value is JSON-encoded, so a string setting reads
    back through `json.loads`; the enabled models come from `agent_models`, the
    default first.
    """
    source = sqlite_path(data_dir)
    if not source.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        values: dict[str, str] = {}
        for query, encoded in (
            (
                (
                    "SELECT s.key, s.value FROM user_settings s "
                    "JOIN users u ON u.id = s.user_id WHERE u.username = 'system'"
                ),
                False,
            ),
            ("SELECT key, value FROM runtime_settings", True),
        ):
            try:
                rows = con.execute(query).fetchall()
            except sqlite3.Error:
                continue
            for key, raw in rows:
                value = _decode(raw) if encoded else raw
                if value:
                    values[str(key)] = str(value)
        try:
            model_rows = con.execute(
                "SELECT id, is_default FROM agent_models ORDER BY is_default DESC, id"
            ).fetchall()
        except sqlite3.Error:
            model_rows = []
    finally:
        con.close()
    base_url = values.get(_BASE_URL_FIELD) or _DEFAULT_BASE_URL
    api_key = values.get(_API_KEY_FIELD)
    models = [str(model_id) for model_id, _default in model_rows]
    if not models and values.get(_KEY_LEGACY_MODELS):
        # Before the model table: a comma-separated setting, first the default.
        legacy = values[_KEY_LEGACY_MODELS].split(",")
        models = [m.strip() for m in legacy if m.strip()]
    if not api_key or not models:
        return None
    return AssistantSettings(base_url=base_url, api_key=api_key, models=models)


def assistant_settings(config: BenchConfig) -> AssistantSettings | None:
    """What to point a launched app's assistant at: `TESTBENCH_ASSISTANT_*` when
    set, else the connection the app's own data dir holds."""
    if config.assistant_base_url and config.assistant_model_list:
        return AssistantSettings(
            base_url=config.assistant_base_url,
            api_key=config.assistant_api_key or "",
            models=config.assistant_model_list,
        )
    return read_assistant_settings(config.assistant_from_data_dir)


def sim_config(config: BenchConfig) -> BenchConfig:
    """The config the sim user is built from: `TESTBENCH_SIM_*` when a key is
    set, else the assistant's own provider (and its default model, unless
    `TESTBENCH_SIM_MODEL` names one), so one configured endpoint serves both."""
    if config.sim_api_key is not None:
        return config
    assistant = assistant_settings(config)
    if assistant is None:
        return config
    update: dict[str, object] = {
        "sim_base_url": assistant.base_url,
        "sim_api_key": assistant.api_key,
    }
    if "sim_model" not in config.model_fields_set:
        update["sim_model"] = assistant.models[0]
    return config.model_copy(update=update)


class AppInstance:
    """One launched pypsa-app process and where it listens."""

    def __init__(
        self,
        process: subprocess.Popen[bytes],
        *,
        base_url: str,
        data_dir: Path,
        log_path: Path,
    ) -> None:
        self.process = process
        self.base_url = base_url
        self.port = int(base_url.rsplit(":", 1)[1])
        self.data_dir = data_dir
        self.log_path = log_path

    @classmethod
    def launch(
        cls,
        config: BenchConfig,
        *,
        data_dir: Path,
        port: int,
        log_path: Path,
        run_concurrency: int = 1,
        otel_endpoint: str | None = None,
    ) -> Self:
        """Start the app from `config.app_repo_path` on `port` with `data_dir`,
        its output appended to `log_path`.
        `otel_endpoint` points the app's turn spans at a console."""
        app_repo = config.app_repo_path
        argv = [
            *shlex.split(config.app_command),
            "--port",
            str(port),
            "--data-dir",
            str(data_dir),
            "--no-browser",
        ]
        env = os.environ.copy()
        env["DATA_DIR"] = str(data_dir)
        env["RUN_CONCURRENCY"] = str(run_concurrency)
        if otel_endpoint is not None:
            env.update(config.instance_telemetry_env())
            env["OTEL_EXPORTER_OTLP_ENDPOINT"] = otel_endpoint
        data_dir.mkdir(parents=True, exist_ok=True)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab") as log:
            process = subprocess.Popen(  # noqa: S603 - launching the configured app command by design
                argv, cwd=app_repo, env=env, stdout=log, stderr=subprocess.STDOUT
            )
        return cls(
            process,
            base_url=f"http://127.0.0.1:{port}",
            data_dir=data_dir,
            log_path=log_path,
        )

    @property
    def alive(self) -> bool:
        return self.process.poll() is None

    def stop(self) -> int | None:
        """Terminate the app, killing it past the grace period; its exit code."""
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=_TERMINATE_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        return self.process.returncode

    async def wait_ready(
        self, boot_timeout: float, interval: float = 1.0
    ) -> dict[str, object]:
        """Poll `/api/v1/version/` until it answers, or the process exits, or
        `boot_timeout` passes; the version body on success."""
        deadline = time.monotonic() + boot_timeout
        async with httpx.AsyncClient(base_url=self.base_url, timeout=5.0) as http:
            while True:
                if not self.alive:
                    msg = (
                        f"app exited with code {self.process.returncode} before "
                        f"answering; see {self.log_path}"
                    )
                    raise RuntimeError(msg)
                try:
                    response = await http.get(
                        "/api/v1/version/", headers={"Accept": "application/json"}
                    )
                except httpx.HTTPError:
                    response = None
                if response is not None and response.is_success:
                    body: dict[str, object] = response.json()
                    return body
                if time.monotonic() >= deadline:
                    msg = (
                        f"app at {self.base_url} not ready after {boot_timeout}s; "
                        f"see {self.log_path}"
                    )
                    raise TimeoutError(msg)
                await asyncio.sleep(interval)


class ConsoleInstance:
    """One launched testbench console (`testbench serve`) beside a batch's app.

    Its span store is the testbench data dir's, so the traces a batch
    produced are served again by `browse`; its proxy reads
    point at the batch's app, and the sim settings it is handed make the
    composer's "Let the sim answer" work.
    """

    def __init__(
        self, process: subprocess.Popen[bytes], *, base_url: str, log_path: Path
    ) -> None:
        self.process = process
        self.base_url = base_url
        self.port = int(base_url.rsplit(":", 1)[1])
        self.log_path = log_path

    @classmethod
    def launch(
        cls,
        config: BenchConfig,
        *,
        port: int,
        data_dir: Path,
        app_url: str,
        log_path: Path,
    ) -> Self:
        env = os.environ.copy()
        env.update(
            {
                "TESTBENCH_APP_URL": app_url,
                "TESTBENCH_DATA_DIR": str(data_dir),
                "TESTBENCH_HOST": "127.0.0.1",
                "TESTBENCH_PORT": str(port),
                "TESTBENCH_RESULTS_DIR": str(config.results_dir),
                "TESTBENCH_SIM_MODEL": config.sim_model,
                "TESTBENCH_SIM_BASE_URL": config.sim_base_url,
            }
        )
        if config.sim_api_key is not None:
            env["TESTBENCH_SIM_API_KEY"] = config.sim_api_key
        for key in (
            "TESTBENCH_APP_USER",
            "TESTBENCH_APP_EMAIL",
            "TESTBENCH_APP_PASSWORD",
        ):
            env.pop(key, None)
        data_dir.mkdir(parents=True, exist_ok=True)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "testbench.cli", "serve"],
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        return cls(process, base_url=f"http://127.0.0.1:{port}", log_path=log_path)

    @property
    def alive(self) -> bool:
        return self.process.poll() is None

    def stop(self) -> int | None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=_TERMINATE_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        return self.process.returncode

    async def wait_ready(self, boot_timeout: float, interval: float = 0.5) -> None:
        """Poll the session list until the console answers."""
        deadline = time.monotonic() + boot_timeout
        async with httpx.AsyncClient(base_url=self.base_url, timeout=5.0) as http:
            while True:
                if not self.alive:
                    msg = (
                        f"console exited with code {self.process.returncode} "
                        f"before answering; see {self.log_path}"
                    )
                    raise RuntimeError(msg)
                try:
                    response = await http.get("/api/sessions")
                except httpx.HTTPError:
                    response = None
                if response is not None and response.is_success:
                    return
                if time.monotonic() >= deadline:
                    msg = f"console at {self.base_url} not ready after {boot_timeout}s"
                    raise TimeoutError(msg)
                await asyncio.sleep(interval)
