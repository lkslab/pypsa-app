"""The study topics a project's model covers, as the new-chat hero tiles."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.agent import TopicTile
from pypsa_app.backend.services.projects.workflow import effective_profile
from pypsa_app.backend.workflows.profile import knowledge_for
from pypsa_app.backend.workflows.selection import profile_for_project_url

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project


def topic_tiles(project: Project | None) -> list[TopicTile]:
    """The cards covering the project's model, empty with no topic cards."""
    profile = (
        effective_profile(project)
        if project is not None
        else profile_for_project_url(None)
    )
    handle = knowledge_for(profile)
    if handle is None:
        return []
    return [
        TopicTile(id=topic.id, title=topic.title, question=topic.question)
        for topic in handle.topics()
        if topic.covered
    ]
