# Authorization

Who can do what, and why. Two independent layers: an instance-wide role and account
status on each user, and a project-scoped role resolved per user and project. Nothing else
computes a project role: one ladder resolves it once and every action takes that result
rather than re-deriving it.

## Instance roles and statuses

A user's `role` is one of two values, unrelated to whether the account can sign in at all:

| Role | Capabilities |
|------|--------------|
| `member` | no instance administration; project access is entirely membership-driven |
| `admin` | instance administration: users, backends, settings, cache, and every project, run and session |

A user's `status` is the account lifecycle, independent of role — a disabled admin still
carries the `admin` role, it just cannot sign in:

| Status | Meaning | Enters via |
|--------|---------|------------|
| `pending` | registered but not yet usable | self-registration, when `AUTH_REGISTRATION_APPROVAL` is on |
| `active` | can sign in and act | setup, admin-created users, self-registration with approval off, `POST /api/v1/admin/users/{user_id}/approve`, `POST /api/v1/admin/users/{user_id}/enable` |
| `disabled` | blocked from signing in, sessions revoked | `POST /api/v1/admin/users/{user_id}/disable` (also serves as "reject" for a pending account) |

Transitions: `pending -> active` (`POST /api/v1/admin/users/{user_id}/approve`, 400 unless currently pending) and
`disabled -> active` (`POST /api/v1/admin/users/{user_id}/enable`, 400 unless currently disabled) both leave role
untouched. `POST /api/v1/admin/users/{user_id}/disable` refuses to disable the last remaining admin or the caller's
own account, and revokes every session for the target through the session store.
The gate every route sits behind 401s an
anonymous caller and 403s a pending or disabled one before any project role is even
considered.

## Project roles and the action matrix

A project role is one of three, ranked `viewer < editor < owner`:

| Role | Grants |
|------|--------|
| `viewer` | read the project and its networks, reports, runs |
| `editor` | viewer, plus upload/register/rename/delete a network; create/save/delete a report; create/cancel/delete a run; start or continue an assistant session |
| `owner` | editor, plus rename the project, toggle `instance_visible`, delete the project |

Creating a project needs nothing beyond an active account — the caller becomes its
owner. The ladder resolves the role that governs a given
caller on a given project, in this order:

1. A non-`active` account holds nothing, full stop — status gates before role does.
2. An explicit membership row, if one exists, wins outright.
3. Absent a row, an admin resolves to `owner` through the instance capability
   (`via_admin=True`, see below).
4. Absent both, `instance_visible` opens a `viewer` role to every active
   user — but only while `sharing_instance_visible_enabled` is on (see Sharing
   settings below).
5. Otherwise, no role at all.

The `effective_role` and `via_admin` fields are stamped onto every project-bearing API response
so the frontend never re-derives them either.

Ownership lives only in membership rows — there is no per-project creator
column — so "who owns a project" is always a question about membership, never a
stored field. That also means content inside a shared project (a network, a report, a
run) carries no creator of its own: once multiple members can touch a project,
attributing a network to "whoever uploaded it" would need its own column and its own
lifecycle, which this phase deliberately doesn't add.

No account gets a project for free: creating a user (setup, self-registration,
admin-created users, OIDC JIT provisioning, the local-mode system user) leaves it with
zero projects, same as any other action that doesn't itself create one.

## The assistant's Access

The assistant holds no credential of its own. The user's role on the session's project is re-checked on every tool call, so a role revoked mid-turn takes effect on the next call. The sandbox boundary is in [threat-model.md](threat-model.md).

## Deleting a user

Deleting a user refuses with 409 (`"User still owns N project(s)"`)
while the target still holds an ownership stake in any project — they are the sole
`owner` member of it. A user with no projects, or
whose owned projects all have a co-owner, deletes cleanly: their membership rows
disappear through the foreign-key cascade on the user, and so do every one of
their assistant sessions — that cascade follows the user, not the project, so an
assistant session the user held in a shared project goes with them. What does *not*
go: networks, reports and runs they created in a shared project stay in place, now
unattributed, since those tables carry no creator column for the delete to cascade
from.

## Instance visibility

`instance_visible` is a project's analogue of the old per-row public
visibility: when set, every active user gets a `viewer` role on it with no membership
row of their own (rule 4 above). Toggling it demands `owner`. Listings — the project
list and every facet that filters by project (network/report/run dropdowns) — show a
caller's memberships plus instance-visible projects, nothing more. This is deliberately *not* widened
for admins: the admin capability still reaches any single project by id, but it does not change what shows up in a bulk listing. An admin's
project list looks exactly like a member's until they open a specific project they
hold no membership on.

## Refusal semantics

| Status | When |
|--------|------|
| 401 | no authenticated caller at all |
| 403 | authenticated but `pending` or `disabled`, or an active `member` on an admin route (the id lookup runs after the admin check, so a member cannot probe which ids exist) |
| 404 | authenticated and active, but no role at all on the project (no membership row, not an admin resolving one, not instance-visible) |
| 403 | a role exists but ranks below what the action demands, raised by the service that performs the action |

The project lookups answer "may see" only: they run the ladder and never demand a minimum
role. Every action that writes checks its role itself, so the 403 `"You need the <role> role on this
project."` is the same sentence over HTTP and from the assistant.

A stranger — someone with no membership row on a private project — gets 404, not 403:
a refused project and a nonexistent one must be indistinguishable, or the response
itself would leak that the project exists. This is why the project, network, report and run lookups all resolve access through the
same ladder and raise the same not-found detail whether the row is genuinely missing or
merely invisible to the caller.

## Admin override and its audit event

An admin who resolves access to a project purely through the instance capability —
no membership row of their own — is doing something a plain member could not, and
the ladder logs it as `admin.override`
(fields `actor_id`, `project_id`, `action`), except for a read (`GET`, `HEAD`, `OPTIONS`, or an agent tool call that writes nothing) on a project that
is already open to everyone *and* stays exempt from the audit: that exemption only
holds while `sharing_instance_visible_enabled` is on. With it off,
the ladder grants no implicit viewer from `instance_visible` at all (rule 4 above), so there is no such thing as "already open to everyone"
anymore — every admin `GET` on a project they hold no membership on is a genuine
override on something nobody else can see, and gets audited like any other action.
The two dedicated admin resource routes (`DELETE /admin/runs/{id}`,
`DELETE /admin/sessions/{id}`) go through the same ladder as writes, so they audit when
the admin has no membership row at all (`via_admin`). An admin holding any explicit
membership row, even a viewer one, deletes without an audit line: the membership row
wins on the ladder.

## Sharing settings

Two settings, both server-only and both on by default, gate the two sharing
mechanisms this phase ships:

- `sharing_instance_visible_enabled` (`SHARING_INSTANCE_VISIBLE_ENABLED`) — whether a
  project owner can turn on `instance_visible` at all. Off refuses the flag
  everywhere: `PATCH` on a project 422s (`"Instance-wide visibility is disabled on this instance"`) if it tries to turn the
  flag *on*, the ladder and the project listings stop granting or listing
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

Membership rows are written in one place; its five operations are exposed one-to-one,
all mounted under `/api/v1/projects/{project_id}`:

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
| 404 | `"User not found"` | Adding a member with a `user_id` that matches no user. |
| 409 | `"User is already a member"` | Adding a member with a `user_id` that already has a row. |
| 404 | `"Not a member"` | Changing the role of or removing a `user_id` with no membership row. |
| 409 | `"A project needs at least one owner"` | Changing a role or removing a member would leave a project with zero owner rows (the last-owner rule). |

The last-owner rule is a live count, not a cached flag: both operations
count current owner rows before acting, so it also catches the case where the
caller is demoting or removing themselves as the sole remaining owner.

## Compute backend access

One list decides which compute backends a user may run against, and both the listing route
(`GET /api/v1/runs/backends`) and run creation (`POST /api/v1/runs/`) use it rather than
querying backends directly:

- An admin gets every active backend, allowlist or not — the instance capability
  bypasses the allowlist the same way it bypasses project membership.
- A non-admin gets every active backend with an *empty* allowlist (open to
  everyone) plus every active backend whose allowlist names them; a backend with at
  least one allowlist row is restricted to those named users (plus admins).
- Picking a backend (a `backend_id` on the human route, a name on the assistant's
  backend and run tools) that the caller's list doesn't contain 403s
  with `"You don't have access to the requested backend"`, whether that's because the
  backend is inactive, doesn't exist, or has a non-empty allowlist that excludes them.

An admin manages the allowlist wholesale through
`PUT /api/v1/admin/backends/{backend_id}/allowlist` (body field `user_ids`), which replaces the set atomically —
an unknown id 404s before anything is written, and an empty list clears the
allowlist, reopening the backend to every member.

## Audit events

Every client-relevant security event goes through one logger, `pypsa_app.backend.services.access.audit` (INFO level, `event` doubles as the log message).
Six events, each carrying `actor_id` plus the fields below:

| Event | Extra fields |
|---|---|
| `member.added` | `project_id`, `subject_id`, `role` |
| `member.role_changed` | `project_id`, `subject_id`, `role`, `old_role` |
| `member.removed` | `project_id`, `subject_id`, `role` |
| `project.visibility_changed` | `project_id`, `instance_visible` |
| `admin.override` | `project_id`, `action` |
| `backend.allowlist_changed` | `backend_id`, `added`, `removed` |

`subject_id` is the user a membership change was applied to (as opposed to
`actor_id`, who made the change); `added`/`removed` on `backend.allowlist_changed`
are comma-joined user ids. `project.visibility_changed` is emitted only when the flag
actually flips, and `backend.allowlist_changed` only when the set actually changed. The
five project-scoped events (everything but `backend.allowlist_changed`) always carry
`actor_id` and `project_id`; `backend.allowlist_changed` carries `actor_id` and
`backend_id` instead, with no `project_id`.

## Local mode

Auth is off. The synthetic `system` user is created at boot with `role=admin,
status=active` and is the only account there is, so no role badge or visibility
control has anything to distinguish. The admin router is not mounted at all — the
system user is an admin, so a separate admin surface would
have nothing to gate.
