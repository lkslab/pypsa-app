"""The real Postgres, redis and Garage (S3) a test session runs against.

The controller starts one set in `pytest_configure`, workers rebuild it from
`workerinput`, and fixtures read it through `current()`.

Resolution order per backend:
1. `TEST_POSTGRES_URL` / `TEST_REDIS_URL` / `TEST_S3_URL` win and start nothing.
2. `PYPSA_APP_TEST_BACKENDS=sqlite|postgres|both` pins the database leg, redis and
   S3 follow it (`sqlite` means fake or moto, otherwise real).
   `PYPSA_APP_TEST_REDIS=fake|real` and `PYPSA_APP_TEST_S3=moto|real` override one
   leg alone.
3. Unpinned, a reachable docker daemon turns all real legs on.

A leg that cannot run lands in `Backends.skipped`, or raises `pytest.UsageError`
when required (`PYPSA_APP_TEST_REQUIRE_POSTGRES=1`, `PYPSA_APP_TEST_REQUIRE_REDIS=1`,
`PYPSA_APP_TEST_REQUIRE_S3=1` or a pin naming it).
Set `TESTCONTAINERS_RYUK_DISABLED=true` on docker-out-of-docker.
"""

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

import pytest

POSTGRES_IMAGE = "postgres:18-alpine"
REDIS_IMAGE = "redis:8-alpine"
# Same pin as compose/compose.dev.yaml, a test keeps them in step.
GARAGE_IMAGE = "dxflrs/garage:v1.1.0@sha256:fdb8272fcbe643eef830ee17874d5d4ed623a86501f1acbac8012583113b1c26"  # noqa: E501
# One redis database per xdist worker.
REDIS_DATABASES = 128

_WORKERINPUT_KEY = "pypsa_app_backends"
_PINS = ("sqlite", "postgres", "both")
_REDIS_MODES = ("fake", "real")
_S3_MODES = ("moto", "real")

_GARAGE_REGION = "garage"
_GARAGE_ADMIN_TOKEN = "test-garage-admin-token"
_GARAGE_KEY_ID = "GK0123456789abcdef01234567"
_GARAGE_SECRET = "01234567" * 8  # gitleaks:allow
_GARAGE_TOML = f"""\
metadata_dir = "/var/lib/garage/meta"
data_dir = "/var/lib/garage/data"
db_engine = "lmdb"
replication_factor = 1

rpc_bind_addr = "0.0.0.0:3901"
rpc_public_addr = "127.0.0.1:3901"
rpc_secret = "0000000000000000000000000000000000000000000000000000000000000001"

[s3_api]
s3_region = "{_GARAGE_REGION}"
api_bind_addr = "0.0.0.0:3900"

[admin]
api_bind_addr = "0.0.0.0:3903"
admin_token = "{_GARAGE_ADMIN_TOKEN}"
"""


@dataclass(frozen=True)
class S3Coordinates:
    """What a boto3 client needs, parsed from `Backends.s3_url`."""

    endpoint: str
    access_key_id: str
    secret_access_key: str
    region: str

    @classmethod
    def from_url(cls, url: str) -> "S3Coordinates":
        parts = urlsplit(url)
        if parts.hostname is None or parts.port is None:
            msg = "S3 url needs a host and a port: http://<key id>:<secret>@host:port/"
            raise ValueError(msg)
        if not parts.username or not parts.password:
            msg = "S3 url needs credentials: http://<key id>:<secret>@host:port/"
            raise ValueError(msg)
        regions = parse_qs(parts.query).get("region")
        if not regions or not regions[0]:
            msg = (
                "S3 url needs a region: http://<key id>:<secret>@host:port/?region=<r>"
            )
            raise ValueError(msg)
        return cls(
            endpoint=f"{parts.scheme}://{parts.hostname}:{parts.port}",
            access_key_id=unquote(parts.username),
            secret_access_key=unquote(parts.password),
            region=regions[0],
        )


@dataclass(frozen=True)
class Backends:
    """Connection URLs of the real backends, None for a leg that is off."""

    postgres_url: str | None = None
    redis_url: str | None = None
    s3_url: str | None = None
    skipped: dict[str, str] = field(default_factory=dict)
    started: frozenset[str] = frozenset()
    pin: str | None = None

    def to_workerinput(self) -> dict[str, Any]:
        return {
            "postgres_url": self.postgres_url,
            "redis_url": self.redis_url,
            "s3_url": self.s3_url,
            "skipped": dict(self.skipped),
            "started": sorted(self.started),
            "pin": self.pin,
        }

    @classmethod
    def from_workerinput(cls, data: Mapping[str, Any]) -> "Backends":
        return cls(
            postgres_url=data["postgres_url"],
            redis_url=data["redis_url"],
            s3_url=data["s3_url"],
            skipped=dict(data["skipped"]),
            started=frozenset(data["started"]),
            pin=data["pin"],
        )


_current: Backends | None = None
_containers: list[Any] = []


def current() -> Backends:
    """The session's backend set; an empty one when no hook ran."""
    return _current if _current is not None else Backends()


def install(backends: Backends) -> None:
    global _current
    _current = backends


def workerinput_key() -> str:
    return _WORKERINPUT_KEY


def docker_error() -> str | None:
    """Why no docker daemon is usable, None when one answers."""
    try:
        import docker

        docker.from_env(timeout=5).ping()
    except Exception as exc:  # noqa: BLE001 - any failure means no usable daemon
        return f"no docker daemon: {exc}"
    return None


def docker_reachable() -> bool:
    return docker_error() is None


def _start_postgres() -> tuple[Any, str]:
    from testcontainers.community.postgres import PostgresContainer

    container = PostgresContainer(POSTGRES_IMAGE, driver=None)
    container.start()
    return container, container.get_connection_url()


def _start_redis() -> tuple[Any, str]:
    from testcontainers.community.redis import RedisContainer

    container = RedisContainer(REDIS_IMAGE).with_command(
        f"redis-server --databases {REDIS_DATABASES}"
    )
    container.start()
    url = f"redis://{container.get_container_host_ip()}:{container.get_exposed_port(6379)}/0"
    return container, url


def _admin_call(
    base: str, method: str, path: str, body: Any = None, timeout: float = 5
) -> Any:
    request = urllib.request.Request(
        f"{base}{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {_GARAGE_ADMIN_TOKEN}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        raw = reply.read()
    return json.loads(raw) if raw else None


def _retry(fn: Any, deadline: float, what: str) -> Any:
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - retried until the deadline
            last = exc
            time.sleep(0.25)
    raise RuntimeError(f"{what} not ready: {last}")


def _start_garage() -> tuple[Any, str]:
    import boto3
    from botocore.config import Config
    from testcontainers.core.container import DockerContainer

    container = DockerContainer(GARAGE_IMAGE).with_exposed_ports(3900, 3903)
    data = _GARAGE_TOML.encode()
    container.with_copy_into_container(data, "/etc/garage.toml")
    container.start()
    try:
        host = container.get_container_host_ip()
        admin = f"http://{host}:{container.get_exposed_port(3903)}"
        s3_port = container.get_exposed_port(3900)

        deadline = time.monotonic() + 30
        status = _retry(
            lambda: _admin_call(admin, "GET", "/v1/status"), deadline, "garage admin"
        )
        node = status["node"]
        _admin_call(
            admin,
            "POST",
            "/v1/layout",
            [{"id": node, "zone": "dc1", "capacity": 1073741824, "tags": []}],
        )
        version = _admin_call(admin, "GET", "/v1/layout")["version"]
        _admin_call(admin, "POST", "/v1/layout/apply", {"version": version + 1})
        _admin_call(
            admin,
            "POST",
            "/v1/key/import",
            {
                "accessKeyId": _GARAGE_KEY_ID,
                "secretAccessKey": _GARAGE_SECRET,
                "name": "pypsa-app-tests",
            },
        )
        _admin_call(
            admin,
            "POST",
            f"/v1/key?id={_GARAGE_KEY_ID}",
            {"allow": {"createBucket": True}},
        )

        client = boto3.client(
            "s3",
            endpoint_url=f"http://{host}:{s3_port}",
            aws_access_key_id=_GARAGE_KEY_ID,
            aws_secret_access_key=_GARAGE_SECRET,
            region_name=_GARAGE_REGION,
            config=Config(retries={"max_attempts": 1}, s3={"addressing_style": "path"}),
        )
        _retry(
            lambda: client.create_bucket(Bucket="backends-probe"),
            time.monotonic() + 30,
            "garage S3",
        )
    except BaseException:
        container.stop()
        raise
    url = (
        f"http://{quote(_GARAGE_KEY_ID, safe='')}:{quote(_GARAGE_SECRET, safe='')}"
        f"@{host}:{s3_port}/?region={_GARAGE_REGION}"
    )
    return container, url


def start(env: Mapping[str, str] | None = None) -> Backends:
    """Resolve the set from `env` (default `os.environ`), start it and install it."""
    env = os.environ if env is None else env
    pin = env.get("PYPSA_APP_TEST_BACKENDS") or None
    if pin is not None and pin not in _PINS:
        raise pytest.UsageError(
            f"PYPSA_APP_TEST_BACKENDS={pin!r}: expected one of {', '.join(_PINS)}"
        )
    redis_mode = env.get("PYPSA_APP_TEST_REDIS") or None
    if redis_mode is not None and redis_mode not in _REDIS_MODES:
        raise pytest.UsageError(
            f"PYPSA_APP_TEST_REDIS={redis_mode!r}: "
            f"expected one of {', '.join(_REDIS_MODES)}"
        )
    if redis_mode is None and pin is not None:
        redis_mode = "fake" if pin == "sqlite" else "real"
    s3_mode = env.get("PYPSA_APP_TEST_S3") or None
    if s3_mode is not None and s3_mode not in _S3_MODES:
        raise pytest.UsageError(
            f"PYPSA_APP_TEST_S3={s3_mode!r}: expected one of {', '.join(_S3_MODES)}"
        )
    if s3_mode is None and pin is not None:
        s3_mode = "moto" if pin == "sqlite" else "real"

    # (name, override url, wanted, required, why it is off, start function)
    plan = {
        "postgres": (
            env.get("TEST_POSTGRES_URL") or None,
            pin != "sqlite",
            pin in ("postgres", "both")
            or env.get("PYPSA_APP_TEST_REQUIRE_POSTGRES") == "1",
            "pinned to sqlite",
            _start_postgres,
        ),
        "redis": (
            env.get("TEST_REDIS_URL") or None,
            redis_mode != "fake",
            redis_mode == "real" or env.get("PYPSA_APP_TEST_REQUIRE_REDIS") == "1",
            "pinned to sqlite"
            if not env.get("PYPSA_APP_TEST_REDIS")
            else "PYPSA_APP_TEST_REDIS=fake",
            _start_redis,
        ),
        "s3": (
            env.get("TEST_S3_URL") or None,
            s3_mode != "moto",
            s3_mode == "real" or env.get("PYPSA_APP_TEST_REQUIRE_S3") == "1",
            "pinned to sqlite"
            if not env.get("PYPSA_APP_TEST_S3")
            else "PYPSA_APP_TEST_S3=moto",
            _start_garage,
        ),
    }
    require_vars = {
        "postgres": "PYPSA_APP_TEST_REQUIRE_POSTGRES",
        "redis": "PYPSA_APP_TEST_REQUIRE_REDIS",
        "s3": "PYPSA_APP_TEST_REQUIRE_S3",
    }

    urls: dict[str, str | None] = {"postgres": None, "redis": None, "s3": None}
    skipped: dict[str, str] = {}
    started: set[str] = set()
    daemon_error: str | None = None
    daemon_checked = False
    try:
        for name, (override, wanted, required, off_reason, start_fn) in plan.items():
            if override:
                urls[name] = override
                continue
            if not wanted and not required:
                skipped[name] = off_reason
                continue
            if not daemon_checked:
                daemon_error, daemon_checked = docker_error(), True
            reason = daemon_error
            if daemon_error is None:
                try:
                    container, urls[name] = start_fn()
                except Exception as exc:  # noqa: BLE001 - reported as the skip reason
                    reason = f"{name} container failed to start: {exc}"
                else:
                    _containers.append(container)
                    started.add(name)
            if reason is not None:
                if required:
                    raise pytest.UsageError(
                        f"{name} backend required "
                        f"({require_vars[name]}=1 or a PYPSA_APP_TEST_BACKENDS, "
                        f"PYPSA_APP_TEST_REDIS or PYPSA_APP_TEST_S3 pin): {reason}"
                    )
                skipped[name] = reason
    except BaseException:
        stop()
        raise
    result = Backends(
        urls["postgres"],
        urls["redis"],
        urls["s3"],
        skipped,
        frozenset(started),
        pin,
    )
    install(result)
    return result


def stop() -> None:
    """Stop the containers this process started."""
    global _current
    while _containers:
        _containers.pop().stop()
    _current = None


def summary_line(backends: Backends) -> str | None:
    """One line naming the skipped legs and why, None when nothing was skipped."""
    if not backends.skipped:
        return None
    reasons = list(dict.fromkeys(backends.skipped.values()))
    return (
        f"real backends skipped: {', '.join(backends.skipped)} ({'; '.join(reasons)})"
    )
