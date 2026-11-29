"""The chat interview: a persona talks until it has what it came for.

Concept, app and network personas share this loop - sim reply, assistant
turn, repeat until the sim says DONE or the kind's turn cap is reached. The
only kind-specific step is setup: a network persona's file is uploaded into
the project before the first turn. A seeded persona's opener quotes a
landing tile's sentence, nothing else distinguishes it. Nothing here clones
a workflow; these interviews never run anything.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from testbench.client import TokenTotals
from testbench.evals.base import BaseInterview, elapsed, over_budget
from testbench.evals.sim import build_persona, is_done

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from uuid import UUID

    from testbench.client import AppClient
    from testbench.config import BenchConfig
    from testbench.evals.outcome import Outcome, Status
    from testbench.evals.personas import Persona
    from testbench.evals.sim import SimUser


class ChatInterview(BaseInterview):
    """A concept, app or network persona's interview."""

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
        network_root: Path | None = None,
        suffix: str = "",
    ) -> None:
        super().__init__(
            persona,
            client,
            sim,
            config,
            batch=batch,
            project_id=project_id,
            log=log,
            suffix=suffix,
        )
        self._persona_text = build_persona(persona, "satisfied", 0)
        self.network_root = network_root or config.app_repo_path

    def _network_path(self) -> Path:
        if self.persona.network is None:
            msg = "network persona without a file"
            raise ValueError(msg)
        path = self.network_root / self.persona.network
        if not path.is_file():
            msg = f"network file not found: {path}"
            raise FileNotFoundError(msg)
        return path

    async def run(self) -> Outcome:
        start = time.monotonic()
        status: Status = "max-turns"
        error: str | None = None
        tokens = TokenTotals()
        sim_tokens = TokenTotals()
        turns_used = 0
        cap = self.persona.turn_cap(self.config.max_turns)

        try:
            await self.client.login()
            project_id = await self._ensure_project(workflow=False)
            if self.persona.kind == "network":
                path = self._network_path()
                self.log(f"uploading {path.name}")
                task_id = await self.client.upload_network(project_id, path)
                await self.client.wait_task(task_id)
            session_id = await self._open_session(project_id)

            for _ in range(cap):
                reply = await self._sim_reply(self.dialog)
                sim_tokens = sim_tokens + reply.tokens
                self.dialog.append(("user", reply.text))
                if is_done(reply.text):
                    status = "complete"
                    break
                turns_used += 1
                t0 = time.monotonic()
                turn = await self._send_retrying(session_id, reply.text)
                tokens = tokens + turn.tokens
                self._record(turn, user=reply.text, seconds=elapsed(t0))
                if over_budget(tokens, self.config.token_cap):
                    status = "budget"
                    break
            # Falling out of the loop leaves status at max-turns.
        except Exception as exc:  # noqa: BLE001 - recorded as infra, never raised
            status, error = "infra", repr(exc)

        await self._fetch_project_report()
        return self._outcome(
            status=status,
            error=error,
            turns_used=turns_used,
            wall_seconds=elapsed(start),
            tokens=tokens,
            sim_tokens=sim_tokens,
        )
