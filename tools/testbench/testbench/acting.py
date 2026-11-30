"""Personas and the compose/sim-reply relays that act as the user.

No eval state is created or written here - a batch's `Outcome`/tracker
bookkeeping is the evals harness's job (`testbench/evals/interview.py`). This
module only drives the app the way a human operator of the console would,
one message at a time.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

from testbench.client import AppError, text_of
from testbench.evals.personas import load_personas
from testbench.evals.sim import build_persona
from testbench.schemas import Persona

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from uuid import UUID

    from testbench.client import AppClient
    from testbench.evals.sim import Closure, Dialog, Role

_SATISFIED: Closure = "satisfied"
_CONSULTANT_SIDE_ROLES = ("assistant", "event")


class UnknownPersonaError(Exception):
    """`persona_instructions` was asked for a key no packaged candidate has."""


def _label(kind: str, key: str, country: str | None) -> str:
    return f"{kind}: {key} ({country})" if country else f"{kind}: {key}"


def personas() -> list[Persona]:
    """The packaged persona pool, in the pool files' order."""
    return [
        Persona(
            key=cand.key,
            kind=cand.kind,
            label=_label(cand.kind, cand.key, cand.country),
            topic=cand.topic,
            country=cand.country,
            slug=cand.slug,
            opener=cand.opener,
            has_followup=cand.followup is not None,
        )
        for cand in load_personas()
    ]


def persona_instructions(key: str) -> str:
    """The persona instructions for `key`'s persona, `satisfied` closure.

    An interactive hand-off has no batch closure policy to draw a rerun or
    explore variant from, so this always builds the plain `satisfied` one.
    """
    for cand in load_personas():
        if cand.key == key:
            return build_persona(cand, _SATISFIED, 0)
    msg = f"unknown persona {key!r}"
    raise UnknownPersonaError(msg)


def _text_of(row: dict[str, Any]) -> str:
    """Text parts of one message row, joined with a newline, in order."""
    parts: list[dict[str, Any]] = row.get("parts", {}).get("parts", [])
    return text_of(parts)


def dialog_from_messages(rows: list[dict[str, Any]]) -> Dialog:
    """Fold the app's message rows into the dialog `SimUser.reply` expects.

    An `event` row - the app's own run-verdict notice on resume - reads to
    the sim as more consultant text, the same side as `assistant`, not
    something the simulated user said. A row with no text once its parts are
    joined is skipped.
    """
    dialog: Dialog = []
    for row in rows:
        role = row.get("role")
        if role != "user" and role not in _CONSULTANT_SIDE_ROLES:
            continue
        text = _text_of(row)
        if not text:
            continue
        side: Role = "user" if role == "user" else "consultant"
        dialog.append((side, text))
    return dialog


_TURN_FRAMES_WITH_MESSAGE_ID = ("part", "text-delta", "tool-result")
_OPEN_STATUSES = frozenset({"queued", "streaming"})


def _frame_message_id(event: str, data: dict[str, Any]) -> str | None:
    """The message a `WireFrame` is about, None for a session-wide frame."""
    if event == "message":
        return str(data.get("message", {}).get("id"))
    if event in _TURN_FRAMES_WITH_MESSAGE_ID:
        return str(data.get("message_id"))
    return None


async def compose_stream(
    client: AppClient, session_id: UUID, content: str
) -> AsyncGenerator[tuple[str, dict[str, Any]]]:
    """Post one message and relay its turn's frames for the console UI.

    The stream opens before the post so no frame is lost, and a post failure
    raises before the first yield.
    """
    async with client.stream_session(session_id) as frames:
        message_id = await client.post_message(session_id, content)
        yield "message", {"message_id": str(message_id)}
        try:
            async for event, data in frames:
                if _frame_message_id(event, data) != str(message_id):
                    continue
                yield event, data
                if (
                    event == "message"
                    and data["message"]["status"] not in _OPEN_STATUSES
                ):
                    break
        except AppError as exc:
            yield "error", {"detail": exc.detail}
        except httpx.HTTPError as exc:
            yield "error", {"detail": str(exc)}
    yield "end", {}
