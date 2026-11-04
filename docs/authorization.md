# Authorization

Who can do what, and why. Two independent layers: an instance-wide role and account
status on `User`, and a project-scoped role resolved per `(user, project)` pair by
`src/pypsa_app/backend/services/access/policy.py`. Nothing else computes a project role —
the one ladder in `services/access/resolve.py` (called by route dependencies in
`api/deps.py` and by the agent worker) resolves it once into an `Access` and every service
takes that value rather than re-deriving it.

## Instance roles and statuses

`User.role` is one of two values, unrelated to whether the account can sign in at all:

| Role | Capabilities |
|------|--------------|
| `member` | no instance administration; project access is entirely membership-driven |
| `admin` | instance administration: users, backends, settings, cache, and every project, run and session; `services/access/policy.is_admin` is the one test |

`User.status` is the account lifecycle, independent of role — a disabled admin still
carries the `admin` role, it just cannot sign in:

| Status | Meaning | Enters via |
|--------|---------|------------|
| `pending` | registered but not yet usable | self-registration, when `AUTH_REGISTRATION_APPROVAL` is on |
| `active` | can sign in and act | setup, admin-created users, self-registration with approval off, `approve_user`, `enable_user` |
| `disabled` | blocked from signing in, sessions revoked | `disable_user` (also serves as "reject" for a pending account) |

Transitions: `pending -> active` (`approve_user`, 400 unless currently pending) and
`disabled -> active` (`enable_user`, 400 unless currently disabled) both leave role
untouched. `disable_user` refuses to disable the last remaining admin or the caller's
own account, and revokes every session for the target through the session store.
`get_active_user` (`api/deps.py`) is the gate every route sits behind: it 401s an
anonymous caller and 403s a pending or disabled one before any project role is even
considered.

## Project roles and the action matrix

A project role is one of three, ranked `viewer < editor < owner`
(`policy.ROLE_RANK`):

| Role | Grants |
|------|--------|
| `viewer` | read the project and its networks, reports, runs |
| `editor` | viewer, plus upload/register/rename/delete a network; create/save/delete a report; create/cancel/delete a run; start or continue an assistant session |
| `owner` | editor, plus rename the project, toggle `instance_visible`, delete the project |

Creating a project needs nothing beyond an active account — the caller becomes its
owner. `policy.effective_role(user, project)` resolves the role that governs a given
caller on a given project, in this order:

1. A non-`active` account holds nothing, full stop — status gates before role does.
2. An explicit `ProjectMember` row, if one exists, wins outright.
3. Absent a row, an admin resolves to `owner` through the instance capability
   (`via_admin=True` — see below).
4. Absent both, `Project.instance_visible` opens a `viewer` role to every active
   user — but only while `sharing_instance_visible_enabled` is on (see Sharing
   settings below).
5. Otherwise, no role at all.

`effective_role` and `via_admin` are stamped onto every project-bearing API response
so the frontend never re-derives them either.

Ownership lives only in `project_members` rows — there is no per-project creator
column — so "who owns a project" is always a question about membership, never a
stored field. That also means content inside a shared project (a network, a report, a
run) carries no creator of its own: once multiple members can touch a project,
attributing a network to "whoever uploaded it" would need its own column and its own
lifecycle, which this phase deliberately doesn't add.

No account gets a project for free: creating a user (setup, self-registration,
admin-created users, OIDC JIT provisioning, the local-mode system user) leaves it with
zero projects, same as any other action that doesn't itself create one.

## The assistant's Access

The assistant holds no credential. Each tool call resolves a fresh `Access` for the
session's user and project and passes it to a service (through `calls.call` in `backend/agent/calls.py`), so a role
revoked mid-turn takes effect on the next call. Services that write open with
`require(access, ProjectRole.EDITOR)`, and no service acts without an `Access`. The sandbox
boundary and the worker's trust are in [threat-model.md](threat-model.md).

## Deleting a user

`services/accounts/users.py::delete_user` refuses with 409 (`"User still owns N project(s)"`)
while the target still holds an ownership stake in any project — they are the sole
`owner` member of it, per `_sole_owned_project_count`. A user with no projects, or
whose owned projects all have a co-owner, deletes cleanly: their `ProjectMember` rows
disappear through the FK cascade on `project_members.user_id`, and so do every one of
their `AgentSession` rows — that FK cascades on `user_id`, not on the project, so an
assistant session the user held in a shared project goes with them. What does *not*
go: networks, reports and runs they created in a shared project stay in place, now
unattributed, since those tables carry no creator column for the delete to cascade
from.

## Instance visibility

`Project.instance_visible` is a project's analogue of the old per-row public
visibility: when set, every active user gets a `viewer` role on it with no membership
row of their own (rule 4 above). Toggling it demands `owner`. Listings — the project
list and every facet that filters by project (network/report/run dropdowns) — show a
caller's memberships plus instance-visible projects
(`policy.visible_projects_clause`), nothing more. This is deliberately *not* widened
for admins: the admin capability still reaches any single project by id through
`require_project`, but it does not change what shows up in a bulk listing. An admin's
project list looks exactly like a member's until they open a specific project they
hold no membership on.

## Refusal semantics

| Status | When |
|--------|------|
| 401 | no authenticated caller at all |
| 403 | authenticated but `pending` or `disabled`, or an active `member` on an admin route (`require_admin`, `admin_user`, `admin_backend`; the id lookup runs after the admin check, so a member cannot probe which ids exist) |
| 404 | authenticated and active, but no role at all on the project (no membership row, not an admin resolving one, not instance-visible) |
| 403 | a role exists but ranks below what the action demands, raised by the service that performs the action |

The dependencies (`require_project`, `require_report`, `require_run`,
`require_editable_session`, `resolve_body_project`) answer "may see" only: they run the
ladder and hand the route an `Access`, never a minimum role. Every service that writes
opens with `require(access, <role>)`, so the 403 `"You need the <role> role on this
project."` comes from the service, the same sentence over HTTP and from the assistant.
`tests/backend/services/test_services_editor_gate.py` lists every service that takes an `Access` as gated
or read-only and checks both against a write trace.

A stranger — someone with no membership row on a private project — gets 404, not 403:
a refused project and a nonexistent one must be indistinguishable, or the response
itself would leak that the project exists. This is why `require_project`,
`require_network`, `require_report`, and `require_run` all resolve access through the
same `resolve_access` and raise the same `not_found` detail whether the row is
genuinely missing or merely invisible to the caller.

## Admin override and its audit event

An admin who resolves access to a project purely through the instance capability —
no membership row of their own — is doing something a plain member could not, and
`services/access/resolve.py::resolve_access` logs it as `admin.override`
(`extra={actor_id, project_id, action}`), except for a read (`GET`, `HEAD`, `OPTIONS`, or an agent tool call that writes nothing) on a project that
is already open to everyone *and* stays exempt from the audit: that exemption only
holds while `sharing_instance_visible_enabled` is on. With it off,
`effective_role` grants no implicit viewer from `instance_visible` at all (see
`policy.effective_role`), so there is no such thing as "already open to everyone"
anymore — every admin `GET` on a project they hold no membership on is a genuine
override on something nobody else can see, and gets audited like any other action.
The two dedicated admin resource routes (`DELETE /admin/runs/{id}`,
`DELETE /admin/sessions/{id}`) go through the same ladder as writes, so they audit when
the admin has no membership row at all (`via_admin`). An admin holding any explicit
membership row, even a viewer one, deletes without an audit line: the membership row
wins in `effective_role`.

## Sharing settings

Two settings, both server-only and both on by default, gate the two sharing
mechanisms this phase ships:

- `sharing_instance_visible_enabled` (`SHARING_INSTANCE_VISIBLE_ENABLED`) — whether a
  project owner can turn on `instance_visible` at all. Off refuses the flag
  everywhere: `PATCH` on a project 422s (`SharingDisabledError`,
  `"Instance-wide visibility is disabled on this instance"`) if it tries to turn the
  flag *on*, `effective_role` and `visible_projects_clause` stop granting or listing
  the implicit viewer role even on a row that still carries `instance_visible=True`
  from before the setting was flipped, and every response reports
  `instance_visible=False` regardless of what the row holds. Turning the flag *off*
  on a project is never refused.
- `sharing_member_lookup_enabled` (`SHARING_MEMBER_LOOKUP_ENABLED`) — whether
  `GET /api/v1/projects/{project_id}/members/lookup` does substring matching on
  username or email. Off restricts it to an exact (case-insensitive) match on either
  field; a project owner can still add anyone by exact username or email, they just
  lose autocomplete-as-you-type.

## Membership management

`services/projects/members.py` is the only place that writes a `ProjectMember` row;
its five operations are exposed one-to-one by `api/routes/project_members.py`, all
mounted under `/api/v1/projects/{project_id}`:

| Method & path | Minimum role (checked in the service) | Behavior |
|---|---|---|
| `GET /members` | viewer | List every membership row, owners first, then by join order. |
| `POST /members` | owner | Add a user at a given role. |
| `PATCH /members/{user_id}` | owner | Change a member's role. |
| `DELETE /members/{user_id}` | owner | Remove a member. |
| `GET /members/lookup?q=` | owner | Search active users by username/email to add. |

An owner may act on their own membership row — change their own role, remove
themselves — subject to the same rules as acting on anyone else. Refusals:

| Status | Detail | When |
|---|---|---|
| 404 | `"User not found"` | `add_member` given a `user_id` with no matching user. |
| 409 | `"User is already a member"` | `add_member` given a `user_id` that already has a row. |
| 404 | `"Not a member"` | `change_role` or `remove_member` given a `user_id` with no membership row. |
| 409 | `"A project needs at least one owner"` | `change_role` or `remove_member` would leave a project with zero `OWNER` rows (the last-owner rule). |

The last-owner rule is a live count, not a cached flag: `change_role`/`remove_member`
count current `OWNER` rows before acting, so it also catches the case where the
caller is demoting or removing themselves as the sole remaining owner.

## Compute backend access

`services/runs/access.py::get_user_backends` is the single source of which
`ComputeBackendRow`s a user may run against, and both the listing route
(`GET /api/v1/runs/backends`) and run creation (`POST /api/v1/runs/`, via
`resolve_run_target`) call it rather than querying backends directly:

- An admin gets every active backend, allowlist or not — the instance capability
  bypasses the allowlist the same way it bypasses project membership.
- A non-admin gets every active backend with an *empty* allowlist (open to
  everyone) plus every active backend whose allowlist names them; a backend with at
  least one allowlist row is restricted to those named users (plus admins).
- Picking a backend (a `backend_id` on the human route, a name on the assistant's
  `add_backend` and run tools, both through `select_backend`) the caller's `get_user_backends` list
  doesn't contain 403s
  with `"You don't have access to the requested backend"`, whether that's because the
  backend is inactive, doesn't exist, or has a non-empty allowlist that excludes them.

An admin manages the allowlist wholesale through
`PUT /api/v1/admin/backends/{backend_id}/allowlist` (`BackendAllowlistUpdate.user_ids`,
`services/accounts/users.py::set_backend_allowlist`), which replaces the set atomically —
an unknown id 404s before anything is written, and an empty list clears the
allowlist, reopening the backend to every member.

## Audit events

`services/access/audit.py` is the one logger every client-relevant security event goes
through (`pypsa_app.backend.services.access.audit`, INFO level, `event` doubles as the log message).
Six events, each carrying `actor_id` plus the fields below:

| Event | Emitted by | Extra fields |
|---|---|---|
| `member.added` | `members.add_member` | `project_id`, `subject_id`, `role` |
| `member.role_changed` | `members.change_role` | `project_id`, `subject_id`, `role`, `old_role` |
| `member.removed` | `members.remove_member` | `project_id`, `subject_id`, `role` |
| `project.visibility_changed` | `project.update_project`, only when the flag actually flips | `project_id`, `instance_visible` |
| `admin.override` | `services/access/resolve.py::resolve_access` (see above) | `project_id`, `action` |
| `backend.allowlist_changed` | `users.set_backend_allowlist`, only when the set actually changed | `backend_id`, `added`, `removed` |

`subject_id` is the user a membership change was applied to (as opposed to
`actor_id`, who made the change); `added`/`removed` on `backend.allowlist_changed`
are comma-joined user ids. The five project-scoped events (everything but
`backend.allowlist_changed`) go through `audit_event(event, actor=..., project=...,
**fields)`, which always adds `actor_id`/`project_id`; `backend.allowlist_changed`
goes through the parallel `audit_backend_event(event, actor=..., backend=...,
**fields)`, which adds `actor_id`/`backend_id` instead — there is no `project_id` on
a backend event.

## Local mode

Auth is off. The synthetic `system` user is created at boot with `role=admin,
status=active` and is the only account there is, so no role badge or visibility
control has anything to distinguish. The admin router is not mounted at all — the
system user is an admin, so a separate admin surface would
have nothing to gate.
