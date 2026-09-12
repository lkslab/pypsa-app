"""Shared user fixtures: creation, auth-override, and the app_factory admin.

Consolidates the per-file ``add_user``/``authenticate_as``/``anonymous``
duplicates that used to live in each route test module.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session


def add_user(
    db: Session,
    *,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    """A committed user with a unique username, active by default."""
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def authenticate_as(app: FastAPI, user: User) -> None:
    """Override the app's identity dependency to resolve as ``user``.

    Re-reads the row from its own session per call, like the real dependency
    does, so a status/role change committed mid-test is picked up rather than
    serving a stale detached instance.
    """
    user_id = user.id

    async def _override() -> User | None:
        with new_session() as session:
            return session.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _override


def anonymous(app: FastAPI) -> None:
    """Override the app's identity dependency to resolve as no one."""

    async def _none() -> None:
        return None

    app.dependency_overrides[get_current_user_optional] = _none


def admin_user(db: Session) -> User:
    """The admin ``app_factory`` seeds by default (username "system")."""
    user = db.scalar(select(User).where(User.username == "system"))
    if user is None:
        msg = "app_factory did not seed the 'system' admin user"
        raise AssertionError(msg)
    return user


def add_project(
    db: Session,
    owner: User,
    *,
    instance_visible: bool = False,
    name: str = "proj",
    is_personal: bool = False,
) -> Project:
    """A committed project owned by ``owner``, who gets an OWNER membership row."""
    project = Project(
        user_id=owner.id,
        name=name,
        instance_visible=instance_visible,
        is_personal=is_personal,
    )
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def add_member(
    db: Session, project: Project, user: User, role: ProjectRole = ProjectRole.VIEWER
) -> ProjectMember:
    """A committed membership row, giving ``user`` ``role`` on ``project``."""
    member = ProjectMember(project_id=project.id, user_id=user.id, role=role)
    db.add(member)
    db.commit()
    db.refresh(member)
    return member
