"""The patch allowlist: which in-tree targets a test may monkeypatch.

`patch_sites` is an AST scan of `tests/**/*.py` for every `*.setattr(...)`,
`*.delattr(...)`, `mock.patch.object(...)` and `mock.patch("dotted")` call, plus
`*.setitem(...)`, `*.delitem(...)` and `mock.patch.dict(...)`, which count against
the module-level object they mutate. A `pypsa_app.*`,
`runner.*` or `recordstats.*` target must be a `BOUNDARY` stub (a seam at the process
edge) or sit in `GRANDFATHERED` with its exact count. The counts only shrink, a stale
entry fails as loudly as a new site. Run the module as a script to print the table.
"""

from __future__ import annotations

import ast
import sys
from collections import Counter
from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parents[1]
IN_TREE = ("pypsa_app", "runner", "recordstats")
EXTERNAL_MODULES = frozenset(
    {"os", "time", "asyncio", "socket", "smtplib", "shutil", "tempfile", "httpx"}
)

BOUNDARY: frozenset[tuple[str, str]] = frozenset(
    {
        ("pypsa_app.backend.boot", "verify_exec_host_runtime"),
        ("pypsa_app.backend.boot", "pixi_store_dir"),
        ("pypsa_app.backend.boot", "check_server_infrastructure"),
        ("pypsa_app.backend.observability.bootstrap", "configure_logging"),
        ("pypsa_app.backend.settings", "KNOWLEDGE_ROOT"),
        ("pypsa_app.backend.spa", "SPA_DIR"),
        ("pypsa_app.backend.spa", "SPA_INDEX"),
        ("pypsa_app.backend.services.runs.callback", "_post"),
        ("pypsa_app.backend.agent.model", "build_model"),
        ("pypsa_app.backend.utils.validation.socket", "getaddrinfo"),
    }
)

# GRANDFATHERED: owned by issue 27d, which migrates these targets onto seams and
# deletes the entries. Exact counts, the table only shrinks.
GRANDFATHERED: dict[tuple[str, str], int] = {
    ("pypsa_app.backend.agent.calls", "workflow_not_ready"): 1,
    ("pypsa_app.backend.agent.calls", "workflow_status"): 2,
    ("pypsa_app.backend.agent.deps", "TREE_REQUEST_BUDGET"): 2,
    ("pypsa_app.backend.agent.loop", "agent"): 1,
    ("pypsa_app.backend.agent.subagents", "REGISTRY"): 2,
    ("pypsa_app.backend.agent.turn_job", "COMPACT_AT_TOKENS"): 1,
    ("pypsa_app.backend.agent.turn_job", "title_turn"): 3,
    ("pypsa_app.backend.agent.turn_job", "turn_events"): 1,
    ("pypsa_app.backend.api.routes.auth", "send_new_user_pending_email"): 2,
    ("pypsa_app.backend.auth.authenticate", "ensure_system_user"): 1,
    ("pypsa_app.backend.boot", "_prepare_database"): 1,
    ("pypsa_app.backend.database", "new_session"): 2,
    ("pypsa_app.backend.jobs", "LEASE"): 1,
    ("pypsa_app.backend.jobs", "enqueue"): 1,
    ("pypsa_app.backend.jobs", "reclaim"): 1,
    ("pypsa_app.backend.jobs", "release"): 1,
    ("pypsa_app.backend.jobs", "renew"): 2,
    ("pypsa_app.backend.liveness", "deregister"): 1,
    ("pypsa_app.backend.migrations", "run_migrations"): 1,
    ("pypsa_app.backend.migrations", "verify_schema"): 1,
    ("pypsa_app.backend.observability.health", "PROBE_TIMEOUT"): 1,
    ("pypsa_app.backend.services.agent.monitors", "clone_state"): 1,
    ("pypsa_app.backend.services.agent.resume", "open_spec"): 1,
    ("pypsa_app.backend.services.agent.resume", "outcome_text"): 1,
    ("pypsa_app.backend.services.agent.resume", "pending_wakes"): 1,
    ("pypsa_app.backend.services.agent.session_stream", "SSE_WAIT"): 1,
    ("pypsa_app.backend.services.agent.session_view", "_view_fields"): 1,
    ("pypsa_app.backend.services.agent.titles", "derive_title"): 1,
    ("pypsa_app.backend.services.agent.turn_actions", "clone_project_workflow"): 1,
    ("pypsa_app.backend.services.agent.turn_actions", "dispatch_run"): 2,
    ("pypsa_app.backend.services.agent.turn_actions", "get_user_backends"): 1,
    ("pypsa_app.backend.services.agent.turn_actions", "resolve_run_target"): 2,
    ("pypsa_app.backend.services.agent.turn_actions", "select_backend"): 1,
    ("pypsa_app.backend.services.agent.turn_actions", "session_run_view"): 1,
    ("pypsa_app.backend.services.agent.turn_actions", "submit_bundle"): 1,
    ("pypsa_app.backend.services.agent.turn_actions.control", "stop_job"): 1,
    ("pypsa_app.backend.services.agent.turn_sink", "snapshot_turn"): 1,
    ("pypsa_app.backend.services.agent.turn_sink.TurnSink", "finish"): 1,
    ("pypsa_app.backend.services.charts.aggregate", "compute_statistics"): 3,
    ("pypsa_app.backend.services.charts.cache", "ENGINE_SALT"): 1,
    ("pypsa_app.backend.services.charts.limits", "MAX_ROWS"): 2,
    ("pypsa_app.backend.services.charts.sources.cost_treemap", "pair_frame"): 2,
    ("pypsa_app.backend.services.charts.sources.statistics", "compute_statistics"): 2,
    ("pypsa_app.backend.services.llm.catalogue", "probe_model"): 1,
    ("pypsa_app.backend.services.networks.export", "FileResponse"): 1,
    ("pypsa_app.backend.services.networks.ingest", "validate_external_url"): 1,
    ("pypsa_app.backend.services.networks.reconcile", "convert_to_record"): 4,
    ("pypsa_app.backend.services.networks.reconcile", "validate_external_url"): 2,
    ("pypsa_app.backend.services.networks.scan", "ORPHAN_GRACE_SECONDS"): 6,
    ("pypsa_app.backend.services.networks.scan", "enqueue_reconcile"): 1,
    ("pypsa_app.backend.services.projects.local", "open_network_file"): 2,
    ("pypsa_app.backend.services.projects.local", "register_project_dir"): 2,
    ("pypsa_app.backend.services.projects.project", "write_project_identity"): 1,
    ("pypsa_app.backend.services.projects.workflow", "clone_state"): 1,
    ("pypsa_app.backend.services.projects.workflow", "resolve_workflow_selection"): 1,
    ("pypsa_app.backend.services.reports.cell_driver", "os"): 1,
    ("pypsa_app.backend.services.reports.cell_job", "run_cells"): 1,
    ("pypsa_app.backend.services.reports.runs", "exec_payload"): 5,
    ("pypsa_app.backend.services.runs.compute", "ls_files"): 1,
    ("pypsa_app.backend.services.runs.compute", "ssh_control_root"): 1,
    ("pypsa_app.backend.services.runs.compute.adapter.ComputeAdapter", "collect"): 1,
    ("pypsa_app.backend.services.runs.job_logs", "time"): 2,
    ("pypsa_app.backend.services.runs.logs", "LOG_POLL_INTERVAL"): 3,
    ("pypsa_app.backend.services.runs.logs", "_CHUNK_SIZE"): 1,
    ("pypsa_app.backend.services.runs.logs", "_row_terminal"): 1,
    ("pypsa_app.backend.services.runs.reconcile", "stop_job"): 7,
    ("pypsa_app.backend.services.runs.reconcile", "transition"): 1,
    ("pypsa_app.backend.services.study.settle", "_compute"): 1,
    (
        "pypsa_app.backend.settings.Settings",
        "report_run_job_timeout",
    ): 1,  # cell job needs a timeout seam (27d); derived bound is >= 31 s
    ("pypsa_app.backend.workdir.git", "clone_repo"): 7,
    ("pypsa_app.backend.workdir.record", "write_network_record"): 1,
    ("pypsa_app.backend.workdir.tree", "has_workflow"): 1,
    ("pypsa_app.backend.workdir.tree", "resolve_visible"): 1,
    ("pypsa_app.backend.workdir.uploads", "list_staging_ids"): 1,
    ("pypsa_app.backend.workflows.profile", "PROFILES"): 2,
    ("pypsa_app.backend.workflows.selection", "profile_for_url"): 1,
    ("pypsa_app.cli.threading", "Thread"): 1,
    ("pypsa_app.cli.uvicorn", "run"): 1,
    ("pypsa_app.worker.child", "child_entry"): 2,
    ("pypsa_app.worker.jobs.clone", "clone_workflow"): 1,
    ("pypsa_app.worker.jobs.reconcile", "reconcile"): 1,
    ("pypsa_app.worker.jobs.run", "_MAX_CONSECUTIVE_MONITOR_ERRORS"): 1,
    ("pypsa_app.worker.jobs.run", "apply_backend_status"): 1,
    ("pypsa_app.worker.jobs.run", "new_session"): 1,
    ("pypsa_app.worker.jobs.run", "reconcile"): 2,
    ("pypsa_app.worker.jobs.settle", "settle_study_run"): 1,
    ("pypsa_app.worker.loop", "spawn_service"): 1,
    ("pypsa_app.worker.loop.Worker", "_claim_one"): 1,
    ("pypsa_app.worker.loop.Worker", "_shutdown"): 1,
    ("recordstats.RecordReader", "query"): 1,
    ("recordstats.assets", "prepare"): 1,
    ("recordstats.engine", "METRICS"): 1,
    ("recordstats.record", "connect"): 1,
    ("runner.envstore", "DEADLINE_GRACE"): 1,
    ("runner.envstore", "POLL_INTERVAL"): 1,
    ("runner.exechost.app", "build_surfaces"): 2,
    ("runner.exechost.client.ExecHostClient", "start"): 2,
    ("runner.exechost.settings", "host_cpu_count"): 4,
    ("runner.exechost.settings", "host_memory_mib"): 3,
    ("runner.plugin.snakemake_logger_plugin_pypsa_app", "EVIDENCE_TIMEOUT_SECONDS"): 1,
    ("runner.plugin.snakemake_logger_plugin_pypsa_app", "SACCT_TIMEOUT_SECONDS"): 1,
    ("runner.transports.process.ProcessTransport", "spawn_detached"): 1,
    ("runner.transports.slurm_ssh", "DEADLINE_GRACE"): 3,
    ("runner.transports.slurm_ssh", "PROBE_TIMEOUT"): 1,
    ("runner.transports.slurm_ssh", "POLL_INTERVAL"): 4,
    ("runner.transports.slurm_ssh", "SYSTEM_PROFILE_ROOT"): 1,
    ("runner.transports.slurm_ssh.SlurmSshTransport", "resolve_profile"): 1,
    ("runner.vm.host", "Image"): 1,
    ("runner.vm.host", "Sandbox"): 2,
    ("runner.vm.host", "_read_meminfo"): 2,
    ("runner.vm.host", "check_vm_host"): 3,
    ("runner.vm.host", "host_memory_mib"): 2,
    ("runner.vm.host", "kernel_version"): 1,
    ("runner.vm.host", "live_vm_names"): 2,
    ("runner.vm.image", "Image"): 1,
    ("runner.vm.image", "Sandbox"): 1,
    ("runner.vm.image", "prepare_image"): 1,
    ("runner.vm.stream", "STREAM_BACKLOG_CAP"): 2,
    ("runner.vm.transport", "kvm_available"): 2,
}


def _dotted(node: ast.AST) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _bindings(tree: ast.AST) -> dict[str, str]:
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = alias.name
                else:
                    root = alias.name.split(".")[0]
                    bound[root] = root
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return bound


def _resolve(base: str, bound: dict[str, str]) -> str | None:
    head, _, rest = base.partition(".")
    if head not in bound:
        return None
    return f"{bound[head]}.{rest}" if rest else bound[head]


def _target(call: ast.Call, bound: dict[str, str]) -> tuple[str, str] | None:
    func = call.func
    if not isinstance(func, ast.Attribute):
        return None
    dotted_func = _dotted(func) or ""
    args = call.args
    if func.attr in ("setitem", "delitem") or dotted_func.endswith("patch.dict"):
        if not args:
            return None
        first = args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return _split(first.value)
        base = _dotted(first)
        resolved = _resolve(base, bound) if base else None
        return _split(resolved) if resolved else None
    if func.attr in ("setattr", "delattr") or dotted_func.endswith("patch.object"):
        if not args:
            return None
        first = args[0]
        if (
            func.attr in ("setattr", "delattr")
            and isinstance(first, ast.Constant)
            and isinstance(first.value, str)
        ):
            return _split(first.value)
        if len(args) < 2:
            return None
        attr = args[1]
        if not (isinstance(attr, ast.Constant) and isinstance(attr.value, str)):
            return None
        base = _dotted(first)
        resolved = _resolve(base, bound) if base else None
        return (resolved, attr.value) if resolved else None
    if dotted_func.endswith("mock.patch") or dotted_func == "patch":
        if (
            args
            and isinstance(args[0], ast.Constant)
            and isinstance(args[0].value, str)
        ):
            return _split(args[0].value)
    return None


def _split(dotted: str) -> tuple[str, str] | None:
    module, _, attr = dotted.rpartition(".")
    return (module, attr) if module else None


def _bare_patch(call: ast.Call, bound: dict[str, str]) -> bool:
    return isinstance(call.func, ast.Name) and bound.get(call.func.id, "").endswith(
        "mock.patch"
    )


def patch_sites(root: Path = TESTS_ROOT) -> list[tuple[Path, int, str, str]]:
    """Every patch call under `root` as `(file, line, module, attr)`."""
    sites: list[tuple[Path, int, str, str]] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        bound = _bindings(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            target = None
            if _bare_patch(node, bound):
                a = node.args
                if a and isinstance(a[0], ast.Constant) and isinstance(a[0].value, str):
                    target = _split(a[0].value)
            else:
                target = _target(node, bound)
            if target:
                sites.append((path, node.lineno, *target))
    return sites


def _in_tree(module: str) -> bool:
    parts = module.split(".")
    return parts[0] in IN_TREE and parts[-1] not in EXTERNAL_MODULES


def current_table(root: Path = TESTS_ROOT) -> Counter[tuple[str, str]]:
    return Counter(
        (module, attr)
        for _, _, module, attr in patch_sites(root)
        if _in_tree(module) and (module, attr) not in BOUNDARY
    )


def test_scanner_reports_a_planted_site(tmp_path):
    (tmp_path / "test_planted.py").write_text(
        "import pypsa_app.backend.boot\n"
        "from pypsa_app.backend import spa as s\n"
        "import os\n"
        "def test_x(monkeypatch, fake):\n"
        "    monkeypatch.setattr(pypsa_app.backend.boot, 'x', 1)\n"
        "    monkeypatch.setattr(s, 'SPA_DIR', 1)\n"
        "    monkeypatch.setattr(os, 'link', 1)\n"
        "    monkeypatch.setattr(fake, 'cancel', 1)\n"
        "    monkeypatch.setattr('pypsa_app.backend.boot.y', 1)\n"
        "    monkeypatch.setitem(pypsa_app.backend.boot.TABLE, 'k', 1)\n"
        "    monkeypatch.delitem(s.TABLE, 'k')\n"
        "    monkeypatch.delattr(s, 'SPA_INDEX')\n"
        "    monkeypatch.delattr('pypsa_app.backend.boot.z')\n"
        "    monkeypatch.setitem(os.environ, 'K', 'v')\n"
        "    mock.patch.dict('pypsa_app.backend.boot.TABLE', {})\n"
        "    mock.patch.dict(s.MAP, {})\n"
    )
    found = current_table(tmp_path)
    assert found == Counter(
        {
            ("pypsa_app.backend.boot", "x"): 1,
            ("pypsa_app.backend.boot", "y"): 1,
            ("pypsa_app.backend.boot", "z"): 1,
            ("pypsa_app.backend.boot", "TABLE"): 2,
            ("pypsa_app.backend.spa", "TABLE"): 1,
            ("pypsa_app.backend.spa", "MAP"): 1,
        }
    )


def test_no_patch_target_outside_boundary_and_grandfathered():
    table = current_table()
    unlisted = {k: n for k, n in table.items() if k not in GRANDFATHERED}
    assert not unlisted, f"patch targets outside BOUNDARY/GRANDFATHERED: {unlisted}"


def test_grandfathered_counts_are_exact():
    table = current_table()
    drift = {
        k: (n, table.get(k, 0))
        for k, n in GRANDFATHERED.items()
        if table.get(k, 0) != n
    }
    assert not drift, f"(pinned, actual) per target; the table only shrinks: {drift}"


if __name__ == "__main__":
    for (module, attr), n in sorted(current_table().items()):
        sys.stdout.write(f'    ("{module}", "{attr}"): {n},\n')
