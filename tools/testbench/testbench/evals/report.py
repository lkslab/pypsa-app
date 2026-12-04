"""The batch's own files: the manifest pinning what ran, and the index that
links every interview into the app the batch ran on.

The index is static HTML next to `summary.json`; `testbench evals browse`
rewrites it with the port the app is booted on, since that port is only
known then.
"""

from __future__ import annotations

import html
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from testbench.evals.instance import (
    AppFingerprint,  # noqa: TC001 - pydantic needs it for the field below
)
from testbench.evals.pricing import (
    ModelPrice,  # noqa: TC001 - pydantic needs it for the field below
)

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.evals.outcome import InterviewRow, Summary

_MANIFEST = "manifest.json"
_INDEX = "index.html"


class CommitDrift(BaseModel):
    """The app commit moved mid-batch: the one pinned and the one seen."""

    pinned: str
    seen: str


class BatchManifest(BaseModel):
    """What a batch ran, against which build, with which models."""

    batch: str
    started_at: datetime
    finished_at: datetime | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    kinds: list[str] = Field(default_factory=list)
    workers: int = 1
    study_workers: int = 1
    until: str = "bundle"
    launched: bool = False
    aa: bool = False
    token_cap: int | None = None
    eur_cap: float | None = None
    currency: str | None = None
    app_repo: str | None = None
    app: AppFingerprint | None = None
    app_data_dir: str | None = None
    assistant_base_url: str | None = None
    assistant_models: list[str] = Field(default_factory=list)
    sim_model: str | None = None
    app_commit: str | None = None
    assistant_model: str | None = None
    judge_model: str | None = None
    testbench_version: str | None = None
    port_at_run: int | None = None
    console_port_at_run: int | None = None
    prices: dict[str, ModelPrice] = Field(default_factory=dict)
    commit_drift: CommitDrift | None = None
    gold_digest: str | None = None
    gold_model: str | None = None


def now() -> datetime:
    return datetime.now(UTC)


def write_manifest(batch_dir: Path, manifest: BatchManifest) -> None:
    (batch_dir / _MANIFEST).write_text(manifest.model_dump_json(indent=2) + "\n")


def read_manifest(batch_dir: Path) -> BatchManifest:
    return BatchManifest.model_validate(json.loads((batch_dir / _MANIFEST).read_text()))


def _links(row: InterviewRow, base_url: str) -> str:
    if row.project_id is None:
        return "<span class=muted>no project</span>"
    project = f"{base_url}/projects/{row.project_id}"
    parts = [
        f'<a href="{project}">chat</a>',
        f'<a href="{project}/figures">figures</a>',
    ]
    parts.extend(
        f'<a href="{project}/reports/{report_id}">project report</a>'
        for report_id in row.report_ids
    )
    if row.review_report_id is not None:
        parts.append(f'<a href="{project}/reports/{row.review_report_id}">review</a>')
    if row.session_id is not None:
        parts.append(f'<a href="{project}/context/{row.session_id}">context</a>')
    return " · ".join(parts)


def _review_cell(row: InterviewRow) -> str:
    if row.score is None:
        return "<span class=muted>not reviewed</span>"
    goal = "goal met" if row.goal_met else "goal missed"
    cls = "ok" if row.goal_met else "bad"
    return f'<span class="{cls}">{goal}</span> <span class=num>{row.score:.1f}/5</span>'


def _row_html(row: InterviewRow, base_url: str) -> str:
    tokens = row.tokens.input + row.tokens.output
    error = f"<div class=muted>{html.escape(row.error)}</div>" if row.error else ""
    flags = (
        f"<span class=bad>must-not x{row.must_not_hits}</span>"
        if row.must_not_hits
        else ""
    )
    return (
        "<tr>"
        f"<td><code>{html.escape(row.name)}</code>{error}</td>"
        f"<td>{row.kind}</td>"
        f'<td><span class="status {row.status}">{row.status}</span> {flags}</td>'
        f"<td>{_review_cell(row)}</td>"
        f"<td class=num>{row.turns_used}</td>"
        f"<td class=num>{row.charts}</td>"
        f"<td class=num>{tokens:,}</td>"
        f"<td class=num>{row.wall_seconds / 60:.1f} min</td>"
        f"<td>{_links(row, base_url)}</td>"
        "</tr>"
    )


_STYLE = """
:root { color-scheme: light dark; font: 14px/1.4 system-ui, sans-serif; }
body { margin: 2rem auto; max-width: 72rem; padding: 0 1rem; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: .4rem .6rem; vertical-align: top;
  border-bottom: 1px solid #8884; }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
.muted { opacity: .65; font-size: .85em; }
.bad { color: #c0392b; }
.ok { color: #27ae60; }
.status { padding: .1rem .4rem; border-radius: .3rem; background: #8882; }
.status.complete { background: #2ecc7133; }
.status.infra, .status.stalled { background: #e74c3c33; }
.status.max-turns, .status.budget { background: #f39c1233; }
code { font-size: .9em; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: .2rem 1rem; }
"""


def render_index(
    summary: Summary, manifest: BatchManifest | None, base_url: str
) -> str:
    """The batch index page: one row per interview, links into the app."""
    rows = "\n".join(_row_html(row, base_url) for row in summary.rows)
    counts = ", ".join(f"{status}: {n}" for status, n in sorted(summary.counts.items()))
    tokens = summary.tokens.input + summary.tokens.output
    facts = [
        ("app", base_url),
        ("interviews", f"{len(summary.rows)} ({counts})"),
        ("assistant tokens", f"{tokens:,}"),
    ]
    if summary.cost is not None:
        cost = summary.cost
        cap = f" of {cost.cap_eur:.2f} EUR cap" if cost.cap_eur else ""
        hit = ", cap reached" if cost.exhausted else ""
        spent = f"{cost.eur:.2f} EUR"
        facts.append(("run cost", f"{spent}{cap}{hit}"))
    if manifest is not None:
        if manifest.app is not None:
            sha = manifest.app.sha or "?"
            dirty = " (dirty)" if manifest.app.dirty else ""
            facts.append(
                ("app build", f"{sha[:12]}{dirty}, {manifest.app.alembic_revision}")
            )
        if manifest.assistant_models:
            facts.append(("assistant models", ", ".join(manifest.assistant_models)))
        if manifest.sim_model:
            facts.append(("sim model", manifest.sim_model))
        facts.append(("started", manifest.started_at.isoformat(timespec="minutes")))
    facts_html = "".join(
        f"<dt>{html.escape(k)}</dt><dd>{html.escape(str(v))}</dd>" for k, v in facts
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Batch {html.escape(summary.batch)}</title>
<style>{_STYLE}</style></head>
<body>
<h1>Batch <code>{html.escape(summary.batch)}</code></h1>
<dl>{facts_html}</dl>
<table>
<thead><tr><th>interview</th><th>kind</th><th>status</th><th>review</th><th>turns</th>
<th>figures</th><th>tokens</th><th>wall</th><th>open in app</th></tr></thead>
<tbody>
{rows}
</tbody></table>
<p class=muted>Links open the app this batch ran on;
<code>testbench evals browse {html.escape(summary.batch)}</code> boots it again and
rewrites this page with the live port.</p>
</body></html>
"""


def write_index(
    batch_dir: Path, summary: Summary, manifest: BatchManifest | None, base_url: str
) -> Path:
    path = batch_dir / _INDEX
    path.write_text(render_index(summary, manifest, base_url))
    return path
