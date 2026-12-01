"""The general study topics, as the new-chat hero tiles."""

from __future__ import annotations

from pypsa_app.backend.schemas.agent import TopicTile
from pypsa_app.backend.workflows.profile import knowledge_for


def topic_tiles() -> list[TopicTile]:
    """Every general topic card, empty with none."""
    return [
        TopicTile(id=topic.id, title=topic.title, question=topic.question)
        for topic in knowledge_for(None).topics()
    ]
