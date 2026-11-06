"""The compose shape check over rendered-compose JSON fixtures."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).parents[2] / "tools" / "check_compose.py"


def _compliant() -> dict[str, Any]:
    """A compliant render reduced to the checked keys."""
    return {
        "services": {
            "exec-host": {
                "devices": [
                    {"source": "/dev/kvm", "target": "/dev/kvm", "permissions": "rwm"}
                ],
                "environment": {
                    "EXEC_RUNTIME": "microvm",
                    "EXEC_HOST_SECRET": "s" * 16,
                    "EXEC_HOST_PROJECTS_ROOT": "/data/projects",
                    "PIXI_CACHE_DIR": "/data/runner/pixi-cache",
                    "VM_IMAGE": "/data/guest-image/guest.tar",
                    "KVM_GID": "993",
                },
                "volumes": [
                    {"type": "bind", "source": "/r/src", "target": "/app/src"},
                    {
                        "type": "bind",
                        "source": "/r/data-exec/guest-image",
                        "target": "/data/guest-image",
                    },
                    {
                        "type": "bind",
                        "source": "/r/data-exec/runner",
                        "target": "/data/runner",
                    },
                    {"type": "volume", "source": "runner", "target": "/data/runner"},
                ],
            },
            "api": {
                "environment": {
                    "DATABASE_URL": "postgresql://x",
                    "REDIS_URL": "redis://redis",
                    "EXEC_RUNTIME": "microvm",
                    "EXEC_HOST_URL": "http://exec-host:8000",
                    "BACKENDS_FILE": "/etc/pypsa-app/backends.yaml",
                },
                "volumes": [
                    {
                        "type": "bind",
                        "source": "/r/compose/backends.yaml",
                        "target": "/etc/pypsa-app/backends.yaml",
                    }
                ],
            },
            "worker": {
                "environment": {
                    "DATABASE_URL": "postgresql://x",
                    "EXEC_RUNTIME": "microvm",
                }
            },
            "postgres": {"environment": {"POSTGRES_DB": "d"}},
            "redis": {},
        }
    }


def _run(tmp_path: Path, render: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "render.json"
    path.write_text(json.dumps(render))
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), str(path)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_compliant_render_passes(tmp_path: Path) -> None:
    result = _run(tmp_path, _compliant())
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""


def test_the_llm_key_on_the_exec_host_is_refused(tmp_path: Path) -> None:
    render = _compliant()
    render["services"]["exec-host"]["environment"]["AGENT_LLM_API_KEY"] = "sk-x"

    result = _run(tmp_path, render)

    assert result.returncode == 1
    assert "exec-host: env AGENT_LLM_API_KEY" in result.stdout + result.stderr


def test_crafted_render_reports_each_violation_class(tmp_path: Path) -> None:
    render = _compliant()
    services = render["services"]
    services["api"]["devices"] = ["/dev/kvm:/dev/kvm"]
    services["worker"]["environment"]["VM_IMAGE"] = "x"
    services["api"]["environment"]["KVM_GID"] = "1"
    services["worker"]["volumes"] = [
        {"type": "bind", "source": "/r/data/guest-image", "target": "/data/guest-image"}
    ]
    host = services["exec-host"]
    host["environment"]["DATABASE_URL"] = "postgresql://x"
    host["environment"]["EXEC_HOST_URL"] = "http://exec-host:8000"
    host["volumes"].append(
        {
            "type": "bind",
            "source": "/r/b.yaml",
            "target": "/etc/pypsa-app/backends.yaml",
        }
    )
    result = _run(tmp_path, render)
    assert result.returncode == 1
    lines = result.stdout.splitlines() + result.stderr.splitlines()
    text = "\n".join(lines)
    assert "api: /dev/kvm device" in text
    assert "worker: env VM_IMAGE" in text
    assert "api: env KVM_GID" in text
    assert "exec-host: env DATABASE_URL" in text
    assert "exec-host: env EXEC_HOST_URL" in text
    assert "exec-host: volume targeting /etc/pypsa-app" in text
    assert "worker: guest-image volume" in text
    assert len(lines) == 7


def test_environment_as_list_is_understood(tmp_path: Path) -> None:
    render = _compliant()
    render["services"]["api"]["environment"] = ["VM_IMAGE=x", "OTHER"]
    result = _run(tmp_path, render)
    assert result.returncode == 1
    assert "api: env VM_IMAGE" in result.stdout + result.stderr


def test_a_bind_that_contains_exec_host_only_paths_is_a_violation(
    tmp_path: Path,
) -> None:
    render = _compliant()
    host = render["services"]["exec-host"]
    host["volumes"] = [
        {"type": "bind", "source": "/r/data/guest-image", "target": "/g"},
        {"type": "bind", "source": "/r/data/runner/pixi-cache", "target": "/p"},
    ]
    render["services"]["api"]["volumes"].append(
        {"type": "bind", "source": "/r/data", "target": "/data"}
    )
    render["services"]["worker"]["volumes"] = [
        {"type": "bind", "source": "/r/data/runner", "target": "/x"},
        {"type": "bind", "source": "/r/data/projects", "target": "/data/projects"},
    ]
    result = _run(tmp_path, render)

    assert result.returncode == 1
    lines = result.stdout.splitlines() + result.stderr.splitlines()
    assert len(lines) == 2
    assert any(line.startswith("api: volume /r/data contains") for line in lines)
    assert any(line.startswith("worker: volume /r/data/runner") for line in lines)


def test_sibling_binds_outside_the_exec_host_tree_pass(tmp_path: Path) -> None:
    render = _compliant()
    render["services"]["api"]["volumes"].append(
        {"type": "bind", "source": "/r/data", "target": "/data"}
    )
    result = _run(tmp_path, render)

    assert result.returncode == 0, result.stderr


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


def test_a_missing_core_service_is_reported(tmp_path: Path) -> None:
    render = _compliant()
    del render["services"]["redis"]

    result = _run(tmp_path, render)

    assert result.returncode == 1
    assert _output(result).splitlines() == ["services: missing redis"]


def test_an_unexpected_service_is_reported(tmp_path: Path) -> None:
    render = _compliant()
    render["services"]["watchtower"] = {}

    result = _run(tmp_path, render)

    assert result.returncode == 1
    assert _output(result).splitlines() == ["services: unexpected watchtower"]


def test_the_test_only_services_pass(tmp_path: Path) -> None:
    render = _compliant()
    for name in ("dex", "fakellm", "gitserver", "slurm"):
        render["services"][name] = {}

    result = _run(tmp_path, render)

    assert result.returncode == 0, result.stderr


def test_the_runner_volume_outside_the_exec_host_is_one_violation(
    tmp_path: Path,
) -> None:
    render = _compliant()
    render["services"]["worker"]["volumes"] = [
        {"type": "volume", "source": "runner", "target": "/data/runner"}
    ]

    result = _run(tmp_path, render)

    assert result.returncode == 1
    assert _output(result).splitlines() == ["worker: runner volume outside exec-host"]


def test_a_runner_bind_outside_the_exec_host_still_trips_the_bind_rule(
    tmp_path: Path,
) -> None:
    render = _compliant()
    render["services"]["worker"]["volumes"] = [
        {"type": "bind", "source": "/r/data-exec/runner", "target": "/x"}
    ]

    result = _run(tmp_path, render)

    assert result.returncode == 1
    assert _output(result).startswith("worker: volume /r/data-exec/runner")
