"""The one project-access ladder: policy, audit trail and resolution.

`policy.effective_role` resolves the role for a `(user, project)` pair in five
steps. A non-`active` account holds nothing. An explicit `ProjectMember` row wins
outright. Absent a row, an admin resolves to `owner` through the instance
capability (`via_admin=True`). Absent both, `Project.instance_visible` opens
`viewer` to every active user while `sharing_instance_visible_enabled` is on.
Otherwise there is no role. Roles rank by `policy.ROLE_RANK`
(`viewer < editor < owner`), and `policy.is_admin` is the one admin test, since
instance administration is the `admin` role alone, separate from project roles.
Nothing else computes a project role. 404 means the caller holds no role on the
project at all, 403 a role that ranks below what the action demands.

`resolve.resolve_access` runs that ladder once into an `Access` and every service
takes the value rather than re-deriving the role. The `api/deps.py` dependencies
(`require_project`, `require_record`, `require_report`, `require_run`,
`require_editable_session`, `resolve_body_project`) answer only whether the caller
may see the object. They hand the route an `Access`, never a minimum role.
`require_admin`, `admin_user` and `admin_backend` are the admin gate.
Every service that writes opens with `require(access, role)`, so the 403 comes from
the service, the same sentence over HTTP and from the assistant.
`tests/backend/services/test_services_editor_gate.py` lists every service that
takes an `Access` as gated or read-only and checks both against a write trace.

The assistant's `Access` is resolved fresh per tool call through
`backend/agent/calls.py`, so a role revoked mid-turn takes effect on the next call.

`audit.audit_event` logs the project-scoped security events and
`audit.audit_backend_event` the backend-scoped one. Six events are emitted.
`member.added` comes from `members.add_member`, `member.role_changed` from
`members.change_role`, `member.removed` from `members.remove_member`,
`project.visibility_changed` from `project.update_project` (only when the flag
flips), `admin.override` from `resolve.resolve_access`, and
`backend.allowlist_changed` from `users.set_backend_allowlist` (only when the set
changes). `runs/access.get_user_backends` is the single source of which compute
backends a user may run against. `users.delete_user` refuses while the target is
the sole owner of a project, counted by `_sole_owned_project_count`.
"""
