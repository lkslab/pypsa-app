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

from testbench.client import AppError, TokenTotals, TurnInProgress
from testbench.evals.outcome import Outcome, TurnRecord

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from testbench.client import AppClient, TurnResult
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

    # The session artifacts `save_evidence` downloads; a study names its own.
    artifact_names: tuple[str, ...] = ()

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
        self._report_id: UUID | None = None
        self._figures: list[str] = []
        self._custom_figures: list[str] = []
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
        own, say): that turn is streamed to its end first, then the send is
        retried once.
        """
        try:
            turn = await self.client.send(session_id, content)
        except TurnInProgress:
            self.log("a turn is already in progress, waiting for it")
            live = (await self.client.session(session_id)).get("live_message_id")
            if live is not None:
                await self.client.wait_for_turn(session_id, UUID(str(live)))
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
        self._figures.extend(turn.figure_ids)
        self._custom_figures.extend(turn.custom_figure_ids)
        self.turns.append(
            TurnRecord(
                index=len(self.turns),
                user=user,
                event=event,
                text=turn.text,
                status=turn.status,
                tool_calls=turn.calls,
                figure_ids=turn.figure_ids,
                custom_figure_ids=turn.custom_figure_ids,
                report_ids=turn.report_ids,
                tokens=turn.tokens,
                seconds=round(seconds, 3),
            )
        )

    async def _fetch_project_report(self) -> dict[str, Any] | None:
        """The project's Project report row, best-effort; records its id.

        The app makes the report on the first read, so a project that never
        filed anything gets an empty one.
        """
        if self._project_id is None:
            return None
        try:
            report = await self.client.project_report(self._project_id)
        except Exception as exc:  # noqa: BLE001 - evidence only, never fails the interview
            self.log(f"could not read the Project report: {exc!r}")
            return None
        self._report_id = UUID(str(report["id"]))
        return report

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
            report_id=self._report_id,
            figures=self._figures,
            custom_figures=self._custom_figures,
            **fields,
        )

    # evidence

    async def save_evidence(self, dir: Path) -> None:  # noqa: A002 - interface-fixed name
        """Download the artifacts, the Project report and every figure, best-effort.

        A session figure (an upload dropped into chat) lands as
        `figures/<id>`; a project figure bundle (an app-drawn or scripted
        chart) as `figures/<id>/{figure.json,meta.json}`; the project's
        Project report, when it holds anything, as `project_report.md`.
        """
        if self._session_id is None:
            return
        await self._save_project_report(dir)
        await self._save_bundles(dir)
        for name in self.artifact_names:
            try:
                content = await self.client.artifact(self._session_id, name)
            except AppError as exc:
                self.log(f"could not fetch artifact {name}: {exc}")
                continue
            if content is None:
                continue
            artifacts_dir = dir / "artifacts"
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            (artifacts_dir / name).write_text(content)
        for figure_id in self._figures:
            try:
                data = await self.client.figure(self._session_id, figure_id)
            except AppError as exc:
                self.log(f"could not fetch figure {figure_id}: {exc}")
                continue
            # Figure ids can contain a slash, so their parent dirs may need creating.
            dest = dir / "figures" / figure_id
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

    async def _save_project_report(self, dir: Path) -> None:  # noqa: A002 - interface-fixed name
        report = await self._fetch_project_report()
        markdown = str(report.get("markdown") or "") if report else ""
        if not markdown:
            return
        dir.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 - one small evidence file, like the rest of the writer
        (dir / "project_report.md").write_text(markdown)

    async def _save_bundles(self, dir: Path) -> None:  # noqa: A002 - interface-fixed name
        if self._project_id is None:
            return
        for figure_id in dict.fromkeys(self._custom_figures):
            try:
                figure = await self.client.figure_json(self._project_id, figure_id)
                meta = await self.client.figure_meta(self._project_id, figure_id)
            except AppError as exc:
                self.log(f"could not fetch figure bundle {figure_id}: {exc}")
                continue
            dest = dir / "figures" / figure_id
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "figure.json").write_text(json.dumps(figure, indent=2) + "\n")
            (dest / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")


def elapsed(start: float) -> float:
    return round(time.monotonic() - start, 3)
