# Authorization

Who can do what, and why. Two independent layers: an instance-wide role and account
status on `User`, and a project-scoped role resolved per `(user, project)` pair by
`src/pypsa_app/backend/policy.py`. Nothing else computes a project role — route
dependencies in `api/deps.py` resolve it once into an `Access` and every service takes
that value rather than re-deriving it.

## Instance roles and statuses

`User.role` is one of two values, unrelated to whether the account can sign in at all:

| Role | Capabilities |
|------|--------------|
| `member` | none of the four admin capabilities below; project access is entirely membership-driven |
| `admin` | all four `Permission` members: `users:manage`, `backends:manage`, `system:manage`, `projects:manage_all` |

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
4. Absent both, `Project.instance_visible` opens a `viewer` role to every active user.
5. Otherwise, no role at all.

`effective_role` and `via_admin` are stamped onto every project-bearing API response
so the frontend never re-derives them either.

## The personal project

Every user gets exactly one project, named "Personal", created alongside the account
by `ensure_personal_project` — called from setup, self-registration, admin-created
users, OIDC JIT provisioning, and the local-mode system user, so no account is ever
without one. It refuses rename and delete with 409 (`PersonalProjectError`): there is
nothing for the caller to name or remove separately, since it exists unconditionally
and cascades away with the account. Its `instance_visible` flag and description stay
editable like any other project's.

Deleting a user is refused with 409 (`"User still owns N project(s)"`) while they
still hold an ownership stake in any *non-personal* project — either they created it,
or they are its sole `owner` member. The personal project is excluded from that count
on either count: it cascades away with the account by design, and nothing else is left
ownerless by the deletion.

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
| 403 | authenticated but `pending` or `disabled` |
| 404 | authenticated and active, but no role at all on the project (no membership row, not an admin resolving one, not instance-visible) |
| 403 | a role exists but ranks below what the action demands |

A stranger — someone with no membership row on a private project — gets 404, not 403:
a refused project and a nonexistent one must be indistinguishable, or the response
itself would leak that the project exists. This is why `require_project`,
`require_network`, `require_report`, and `require_run` all resolve access through the
same `resolve_access` and raise the same `not_found` detail whether the row is
genuinely missing or merely invisible to the caller.

## Admin override and its audit event

An admin who resolves access to a project purely through the instance capability —
no membership row of their own — is doing something a plain member could not, and
`api/deps.py::audit_admin_override` logs it (`extra={admin_id, project_id, action}`),
except for a read of a project that is already open to everyone (a `GET` on an
`instance_visible` project needs no admin capability to justify). The three dedicated
admin resource routes (`DELETE /admin/networks/{id}`, `DELETE /admin/runs/{id}`,
`DELETE /admin/sessions/{id}`) audit on a slightly wider condition: they fire whenever
the admin has no membership row at all (`via_admin`) *or* holds an explicit membership
that ranks below `editor` — the level the underlying delete would ordinarily demand —
since either way `projects:manage_all` did some of the work a plain membership row
would not have covered.

## Sharing (coming in phase 2)

Two settings are named now so phase 2 can fill them in without another rename:

- `SHARING_INSTANCE_VISIBLE_ENABLED` — whether the `instance_visible` toggle is
  offered at all.
- `SHARING_MEMBER_LOOKUP_ENABLED` — whether a project owner can look up another user
  to add as a member.

Neither exists in `settings.py` yet; this phase ships the roles and the toggle itself,
not the settings that will gate them.

## Local mode

Auth is off. The synthetic `system` user is created at boot with `role=admin,
status=active` and is the only account there is, so no role badge or visibility
control has anything to distinguish. The admin router is not mounted at all — the
system user already holds every admin capability, so a separate admin surface would
have nothing to gate.
