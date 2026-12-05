"""The real Postgres and redis a test session runs against.

The controller starts one set in `pytest_configure`, workers rebuild it from
`workerinput`, and fixtures read it through `current()`.

Resolution order per backend:
1. `TEST_POSTGRES_URL` / `TEST_REDIS_URL` win and start nothing.
2. `PYPSA_APP_TEST_BACKENDS=sqlite|postgres|both` pins the database leg and redis
   follows it (`sqlite` fake, otherwise real). `PYPSA_APP_TEST_REDIS=fake|real`
   overrides redis alone.
3. Unpinned, a reachable docker daemon turns both real legs on.

A leg that cannot run lands in `Backends.skipped`, or raises `pytest.UsageError`
when required (`PYPSA_APP_TEST_REQUIRE_POSTGRES=1`, `PYPSA_APP_TEST_REQUIRE_REDIS=1`
or a pin naming it). Set `TESTCONTAINERS_RYUK_DISABLED=true` on docker-out-of-docker.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest

POSTGRES_IMAGE = "postgres:18-alpine"
REDIS_IMAGE = "redis:8-alpine"
# One redis database per xdist worker.
REDIS_DATABASES = 128

_WORKERINPUT_KEY = "pypsa_app_backends"
_PINS = ("sqlite", "postgres", "both")
_REDIS_MODES = ("fake", "real")


@dataclass(frozen=True)
class Backends:
    """Connection URLs of the real backends, None for a leg that is off."""

    postgres_url: str | None = None
    redis_url: str | None = None
    skipped: dict[str, str] = field(default_factory=dict)
    started: frozenset[str] = frozenset()
    pin: str | None = None

    def to_workerinput(self) -> dict[str, Any]:
        return {
            "postgres_url": self.postgres_url,
            "redis_url": self.redis_url,
            "skipped": dict(self.skipped),
            "started": sorted(self.started),
            "pin": self.pin,
        }

    @classmethod
    def from_workerinput(cls, data: Mapping[str, Any]) -> "Backends":
        return cls(
            postgres_url=data["postgres_url"],
            redis_url=data["redis_url"],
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
    }
    require_vars = {
        "postgres": "PYPSA_APP_TEST_REQUIRE_POSTGRES",
        "redis": "PYPSA_APP_TEST_REQUIRE_REDIS",
    }

    urls: dict[str, str | None] = {"postgres": None, "redis": None}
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
                        f"({require_vars[name]}=1 or a PYPSA_APP_TEST_BACKENDS or "
                        f"PYPSA_APP_TEST_REDIS pin): {reason}"
                    )
                skipped[name] = reason
    except BaseException:
        stop()
        raise
    result = Backends(urls["postgres"], urls["redis"], skipped, frozenset(started), pin)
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
