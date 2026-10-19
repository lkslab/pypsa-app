"""Turn a session's message log into the model's history entries.

The final user or event row is the new prompt, never part of history.
"""

from typing import Any

from pypsa_app.backend.models import AgentMessage, AgentSession, MessageStatus
from pypsa_app.backend.services.agent.versions import (
    PROMPT_ROLES,
    active_messages,
    prompt_text,
    text_of,
)


def _compaction_cut(
    messages: list[AgentMessage], final_prompt_index: int | None
) -> tuple[int, str] | None:
    """Where the newest compaction starts the tail, and its summary.

    The newest complete row before the final prompt carrying a summary. The
    tail begins at that turn's own prompt, else at the row itself.
    """
    bound = len(messages) if final_prompt_index is None else final_prompt_index
    for i in range(bound - 1, -1, -1):
        row = messages[i]
        if (
            row.role == "assistant"
            and row.status == MessageStatus.COMPLETE
            and row.compact_summary is not None
        ):
            start = next((j for j in range(i) if messages[j].id == row.prompt_id), i)
            return start, row.compact_summary
    return None


def build_history(session: AgentSession) -> list[dict[str, Any]]:
    """Prior turns as history entries, the payload the turn loop takes.

    A prompt row followed by a complete assistant row with `model_messages` is
    skipped, since that blob already holds the prompt.
    """
    messages = active_messages(session)
    final_prompt_index = max(
        (i for i, m in enumerate(messages) if m.role in PROMPT_ROLES),
        default=None,
    )

    history: list[dict[str, Any]] = []
    start = 0
    cut = _compaction_cut(messages, final_prompt_index)
    if cut is not None:
        start, summary = cut
        history.append({"kind": "summary", "content": summary})
    for i, message in enumerate(messages):
        if i < start or i == final_prompt_index:
            continue
        if message.role in PROMPT_ROLES:
            next_message = messages[i + 1] if i + 1 < len(messages) else None
            if (
                next_message is not None
                and next_message.role == "assistant"
                and next_message.status == MessageStatus.COMPLETE
                and next_message.model_messages is not None
            ):
                continue
            text = prompt_text(message)
            if text:
                history.append({"kind": "text", "role": "user", "content": text})
        elif message.role == "assistant":
            if message.status != MessageStatus.COMPLETE:
                continue
            if message.model_messages is not None:
                history.append({"kind": "recorded", "messages": message.model_messages})
            else:
                text = text_of(message)
                if text:
                    history.append(
                        {"kind": "text", "role": "assistant", "content": text}
                    )
    return history
