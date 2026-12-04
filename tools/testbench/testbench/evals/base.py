"""What every interview kind shares: the session, the dialog, the evidence.

A subclass drives the loop (`run`) its kind needs - a study's state machine
over bundle, run and resume, or a chat's plain exchange until the sim says
DONE - on top of the project, session, turn bookkeeping and evidence
download kept here.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import TYPE_CHECKING, Any
from uuid import UUID

import yaml

from testbench.client import AppError, TokenTotals, TurnInProgress
from testbench.evals.outcome import Outcome, StudySnapshot, TurnRecord

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from testbench.client import AppClient, AppCost, TurnResult
    from testbench.config import BenchConfig
    from testbench.evals.personas import Persona
    from testbench.evals.sim import Dialog, SimReply, SimUser

# Module global so tests can monkeypatch it to 0 and keep the retry path fast.
SIM_RETRY_DELAY = 20.0


class TurnErroredTwiceError(Exception):
    """A consultant turn errored on both the original send and its resend."""


def consultant_text(turn: TurnResult) -> str:
    """The turn's text plus one [tool: name] line per tool call."""
    lines = [turn.text, *(f"[tool: {name}]" for name in turn.tool_calls)]
    return "\n".join(lines)


def over_budget(tokens: TokenTotals, cap: int) -> bool:
    return tokens.input + tokens.output > cap


class BaseInterview:
    """One simulated interview against a live pypsa-app instance."""

    def __init__(  # noqa: PLR0913 - interface-fixed signature
        self,
        persona: Persona,
        client: AppClient,
        sim: SimUser,
        config: BenchConfig,
        *,
        batch: str,
        project_id: UUID | None = None,
        log: Callable[[str], None] = print,
        suffix: str = "",
    ) -> None:
        self.persona = persona
        self.client = client
        self.sim = sim
        self.config = config
        self.batch = batch
        self.project_id = project_id
        self.log = log
        self.name = f"{batch}-{persona.name}{suffix}"
        # The model the app reports for the session, once it is open.
        self._session_model: str | None = None
        self._persona_text = ""
        self._session_id: UUID | None = None
        self._project_id: UUID | None = project_id
        # Every `chart` and `chart-ref` part over the interview, in order, and
        # every report its messages link, first-seen order.
        self._charts: list[dict[str, Any]] = []
        self._report_ids: list[str] = []
        self.dialog: Dialog = []
        self.turns: list[TurnRecord] = []

    @property
    def session_id(self) -> UUID | None:
        return self._session_id

    async def run(self) -> Outcome:
        """Drive the interview to its outcome; each kind's loop."""
        raise NotImplementedError

    # setup

    async def _ensure_project(self, *, workflow: bool) -> UUID:
        """The project the session lives in: the one given (its workflow
        cloned out of band), else a fresh one, with the workflow cloned when
        the kind runs anything."""
        if self._project_id is None:
            self._project_id = await self.client.create_project(f"eval-{self.name}")
            if workflow:
                await self.client.ensure_workflow(self._project_id)
        return self._project_id

    async def _open_session(self, project_id: UUID) -> UUID:
        row = await self.client.create_session(
            project_id, self.name, model=self.config.assistant_model
        )
        self._session_id = UUID(str(row["id"]))
        self._session_model = row.get("model")
        return self._session_id

    # the exchange

    async def _sim_reply(self, dialog: Dialog) -> SimReply:
        try:
            return await self.sim.reply(self._persona_text, dialog)
        except Exception as exc:  # noqa: BLE001 - retry once, then infra
            self.log(f"sim reply failed ({exc!r}), retrying")
            await asyncio.sleep(SIM_RETRY_DELAY)
            return await self.sim.reply(self._persona_text, dialog)

    async def _send_retrying(self, session_id: UUID, content: str) -> TurnResult:
        """Send one user message, resending once on an errored turn.

        A 409 means the session is mid-turn (a resume the app started on its
        own, say): that turn is awaited to its end first, then the send is
        retried once.
        """
        try:
            turn = await self.client.send(session_id, content)
        except TurnInProgress:
            self.log("a turn is already in progress, waiting for it")
            live = await self.client.live_message_id(session_id)
            if live is not None:
                await self.client.wait_for_turn(session_id, live)
            turn = await self.client.send(session_id, content)
        if turn.status == "error":
            self.log("turn errored, resending")
            turn = await self.client.send(session_id, content)
            if turn.status == "error":
                msg = "consultant turn errored twice"
                raise TurnErroredTwiceError(msg)
        return turn

    def _record(
        self,
        turn: TurnResult,
        *,
        user: str | None,
        seconds: float,
        event: str | None = None,
    ) -> None:
        """Book one assistant turn: the dialog line, the figures, the record."""
        if event is not None:
            self.dialog.append(("consultant", event))
        self.dialog.append(("consultant", consultant_text(turn)))
        self._charts.extend(turn.charts)
        self._report_ids.extend(turn.report_ids)
        self.turns.append(
            TurnRecord(
                index=len(self.turns),
                user=user,
                event=event,
                text=turn.text,
                status=turn.status,
                tool_calls=turn.calls,
                charts=len(turn.charts),
                report_ids=turn.report_ids,
                tokens=turn.tokens,
                seconds=round(seconds, 3),
            )
        )

    async def _assistant_cost(self) -> AppCost | None:
        """The session's assistant cost off the app's ledger, left unrecorded
        when the read fails."""
        if self._session_id is None:
            return None
        try:
            return await self.client.session_cost(self._session_id)
        except Exception as exc:  # noqa: BLE001 - the cost is a record, not a result
            self.log(f"assistant cost unavailable: {exc!r}")
            return None

    def _outcome(self, **fields: Any) -> Outcome:
        """The outcome with every shared identity field filled in."""
        return Outcome(
            name=self.name,
            batch=self.batch,
            kind=self.persona.kind,
            key=self.persona.key,
            topic=self.persona.topic,
            country=self.persona.country,
            seeded=self.persona.seeded,
            assistant_model=self._session_model or self.config.assistant_model,
            session_id=self._session_id,
            project_id=self._project_id,
            report_ids=list(dict.fromkeys(self._report_ids)),
            charts=len(self._charts),
            **fields,
        )

    def skipped(self, reason: str) -> Outcome:
        """The outcome of an interview the batch never started (its cap was
        reached before its turn came): status `budget`, nothing else."""
        self.log(f"skipped: {reason}")
        return self._outcome(
            status="budget",
            error=reason,
            turns_used=0,
            wall_seconds=0.0,
            tokens=TokenTotals(),
            sim_tokens=TokenTotals(),
        )

    # study snapshot

    async def _snapshot(self, session_id: UUID, stage: str) -> StudySnapshot:
        """The session's study as it stands, tagged with the interview's `stage`."""
        study = await self.client.study(session_id)
        return StudySnapshot.from_study(study, stage)

    # evidence

    async def save_evidence(self, dir: Path) -> None:  # noqa: A002 - interface-fixed name
        """Write the interview's reports, figures and study artifacts, best-effort."""
        if self._session_id is None:
            return
        await self._save_reports(dir)
        await self._save_charts(dir)
        await self._save_study(dir, self._session_id)

    async def _save_reports(self, dir: Path) -> None:  # noqa: A002 - interface-fixed name
        sections: list[str] = []
        for report_id in dict.fromkeys(self._report_ids):
            try:
                report = await self.client.report(report_id)
            except AppError as exc:
                self.log(f"could not fetch report {report_id}: {exc}")
                continue
            sections.append(f"## {report['name']}\n\n{report.get('markdown') or ''}")
        if not sections:
            return
        dir.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 - one small evidence file, like the rest of the writer
        (dir / "project_report.md").write_text("\n\n".join(sections).rstrip() + "\n")

    async def _save_charts(self, dir: Path) -> None:  # noqa: A002 - interface-fixed name
        boards: dict[tuple[str, str, str], dict[str, Any] | None] = {}
        for position, part in enumerate(self._charts):
            if part.get("type") == "chart":
                name, definition, title = (
                    f"chart-{position}",
                    part["definition"],
                    part["title"],
                )
            else:
                key = (str(part["project_id"]), part["scope_kind"], part["scope_id"])
                if key not in boards:
                    boards[key] = await self._read_board(*key)
                found = next(
                    (
                        figure
                        for figure in (boards[key] or {}).get("figures", [])
                        if figure["entry_id"] == part["entry_id"]
                    ),
                    None,
                )
                if found is None:
                    self.log(f"could not resolve chart-ref {part['entry_id']}")
                    continue
                name, definition, title = (
                    part["entry_id"],
                    found["definition"],
                    found["title"],
                )
            dest = dir / "figures" / name
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "figure.json").write_text(json.dumps(definition, indent=2) + "\n")
            meta = {"kind": definition["source"], "title": title}
            (dest / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")

    async def _read_board(
        self, project_id: str, scope_kind: str, scope_id: str
    ) -> dict[str, Any] | None:
        try:
            return await self.client.board(UUID(project_id), scope_kind, scope_id)
        except AppError as exc:
            self.log(f"could not fetch the {scope_kind} board {scope_id}: {exc}")
            return None

    async def _save_study(self, dir: Path, session_id: UUID) -> None:  # noqa: A002 - interface-fixed name
        try:
            study = await self.client.study(session_id)
        except AppError as exc:
            self.log(f"could not fetch the study: {exc}")
            return
        if study is None:
            return
        files = {"specs.yaml": study.get("specs"), "bundle.yaml": study.get("bundle")}
        for name, content in files.items():
            if not content:
                continue
            artifacts_dir = dir / "artifacts"
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            (artifacts_dir / name).write_text(yaml.safe_dump(content, sort_keys=False))


def elapsed(start: float) -> float:
    return round(time.monotonic() - start, 3)
