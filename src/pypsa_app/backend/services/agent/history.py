"""Turn a session's message log into the agent service's history entries.

The only place `TurnRequest.history` is built. A caller passes the final user
or event row's text as the separate `prompt` keyword instead, so it is never
duplicated into history here.
"""

from typing import Any

from pypsa_app.backend.models import AgentMessage, AgentSession, MessageStatus
from pypsa_app.backend.services.agent.versions import active_messages

_PROMPT_ROLES = {"user", "event"}


def _text_of(message: AgentMessage) -> str:
    return "".join(
        p.get("text", "")
        for p in (message.parts or {}).get("parts", [])
        if p.get("type") == "text"
    )


def build_history(session: AgentSession) -> list[dict[str, Any]]:
    """Prior turns as history entries, the payload the agent service takes.

    A user or event row immediately followed by a complete assistant row that
    carries `model_messages` is skipped: that recorded blob already starts
    with its own copy of the prompt. The final user or event row is the new
    prompt, not history, and is dropped regardless of what follows it.
    """
    messages = active_messages(session)
    final_prompt_index = max(
        (i for i, m in enumerate(messages) if m.role in _PROMPT_ROLES),
        default=None,
    )

    history: list[dict[str, Any]] = []
    for i, message in enumerate(messages):
        if i == final_prompt_index:
            continue
        if message.role in _PROMPT_ROLES:
            next_message = messages[i + 1] if i + 1 < len(messages) else None
            if (
                next_message is not None
                and next_message.role == "assistant"
                and next_message.status == MessageStatus.COMPLETE
                and next_message.model_messages is not None
            ):
                continue
            text = _text_of(message)
            if text:
                history.append({"kind": "text", "role": "user", "content": text})
        elif message.role == "assistant":
            if message.status != MessageStatus.COMPLETE:
                continue
            if message.model_messages is not None:
                history.append({"kind": "recorded", "messages": message.model_messages})
            else:
                text = _text_of(message)
                if text:
                    history.append(
                        {"kind": "text", "role": "assistant", "content": text}
                    )
    return history
