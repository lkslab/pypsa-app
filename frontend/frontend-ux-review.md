# Frontend UX / user-flow review

Full-surface UX audit of `frontend/app/src` (2026-08-11). Companion to
`frontend-review-action-items.md`, which covers code quality. This one covers what a user
experiences: flows, discoverability, feedback, error recovery, accessibility, copy.

Overall verdict: the workbench shell is unusually solid. Layout, tab and per-tab state
persistence, the empty-vs-error distinction, deleted-resource recovery screens, the
centralized confirm system and the registry-driven consistency (carrier colors, grouped
columns) are better than most production apps. The weak spots cluster at the edges:
the first five minutes of a new user, the failure path of a long run, getting data back
out, and feedback on writes. Items are ordered by priority. File references were spot
checked; the two P0 items were verified directly in the code.

---

## P0 — Broken or destructive flows

### 0.1 The password login form never renders; demo deployments are unenterable
`features/auth/LoginPage.tsx:31` checks `p.type === "password"`, but the backend emits
`AuthProviderInfo(id="password", name="Password", type="credentials")`
(`src/pypsa_app/backend/api/routes/auth.py:61`). `passwordProvider` is always false.
Since password auth is only legal in demo mode, and demo mode excludes OAuth
(`settings.py` validators), a demo deployment shows "No login providers configured." and
nobody can sign in.
**Fix:** match on `p.id === "password"` (or align the backend `type`), add a login-page
test asserting the form renders for the demo provider shape. Follow-ups: surface the demo
credentials on the card (or a one-click "Enter the demo" button), and caption OAuth vs
password blocks so users know which is which.

### 0.2 Report deletion has no confirmation, from two entry points, and no undo
`features/reports/ReportsListPage.tsx:102` and `features/reports/ReportPage.tsx:135` call
`remove.mutate(...)` straight from a dropdown item. Networks and runs (cheaper to
recreate than an authored report) do confirm via the shared `ConfirmDialog`. `ReportPage`
also closes the tab before the delete resolves, so a failed delete leaves the report
alive with its tab gone.
**Fix:** add `{ kind: "deleteReport"; id; label }` to `stores/dialogs.ts` and wire it
through `AppDialogs` like every other destructive action. Move `closeDeletedTab` into
`useDeleteReport.onSuccess` (the pattern `useDeleteNetwork` already uses). Add an Undo
action to the success toast if feasible.

### 0.3 No root error boundary; a throw in shell chrome white-screens the app
`ErrorBoundary` wraps editor content (`EditorGroup.tsx:117`) and dock content
(`Dock.tsx:207`) but not `App.tsx`, `TitleBar`, `StatusBar`, `TabStrip`, `AppDialogs` or
`CommandPalette`. A throw in e.g. `StatusBar` (reads `network.dimensions`) unmounts
everything to a blank page.
**Fix:** one boundary around `RootLayout` with a "Reload app" action. Also stop showing
the raw JS exception message in `ErrorBoundary.tsx:22`; generic message plus collapsible
details.

### 0.4 Deleting a user silently cascades to all their data while the confirm says "loses access"
`features/admin/confirms.tsx:18` says "'X' loses access immediately." Reality: every
owner FK is `ondelete="CASCADE"` (`backend/models.py`), so all their networks (including
public ones others rely on), runs, reports and files are destroyed.
**Fix:** fetch `GET /admin/users/{id}/stats` (already exists, unused) and state the blast
radius ("also permanently deletes 12 networks (4.3 GB), 31 runs, 6 reports, including 3
public networks"). Type-to-confirm for this one. Offer "set to pending" as the
non-destructive alternative.

### 0.5 Unsaved report work can be lost silently
Reports autosave on an 800 ms debounce. On failure the only signal is a small muted
"Not saved" chip (`ReportPage.tsx:162`); there is no `beforeunload` guard anywhere, no
dirty indicator on the tab, no retry affordance, and the 401 handler
(`lib/api/client.ts:45-57`) hard-navigates to login, destroying in-flight edits with no
message. A save conflict (`use-report.ts:74-79`) replaces the local draft wholesale while
the toast reads like a routine refresh.
**Fix:** `beforeunload` while unsaved, confirm on closing a dirty tab, dirty dot in the
tab, make the chip destructive-colored and clickable ("Not saved — Retry"), and on
conflict say "your unsaved changes were discarded" with an Undo/restore action. Render
"Saving… / Saved" from the already-computed `draft.saving`.

---

## P1 — Core-loop gaps (biggest wins for "intuitive")

### The run loop

### 1.1 A failed run says "Failed" and nothing else
No error/reason is surfaced on the run detail header. `wf.errors` is rendered in a proper
destructive box, but only inside the Workflow tab with no badge hinting it has content
(`RunDetailPage.tsx:121-126`). Diagnosis means scrolling thousands of log lines with no
search.
**Fix:** hoist a failure summary (last error-matching log lines, or `wf.errors`) into a
banner on the detail header. Error-dot on the Workflow tab. Explain FAILED vs ERROR.

### 1.2 No re-run / duplicate / retry
Row menus and the detail header offer Cancel and Delete only. After a failed multi-hour
run, the user retypes 9 fields, reading values off the raw JSON Config tab.
**Fix:** "Re-run" on the detail header and list rows, opening `CreateRunDialog` prefilled
from `RunResponse` (all fields are present). Persist the last-used form as default for a
blank New run.

### 1.3 Run outputs cannot be imported as networks after the fact
Output `.nc` files get only a download icon (`RunDetailPage.tsx:203-217`). The only way
into the app is predicting the path in the "Import networks" textarea before launch,
which is itself buried under Advanced. Forget it and the workaround is download +
re-upload a multi-GB file.
**Fix:** "Import as network" action next to `.nc` outputs (server-side copy as a
background task). Promote "Import networks after run" out of Advanced with a sane default.

### 1.4 No notification when a long run finishes
No toast on terminal transition, no `Notification`, no `document.title` change, no
favicon badge. Users of hour-long jobs must remember to check back. Meanwhile "Run
deleted" gets a toast.
**Fix:** toast with "Open run" action on terminal transition; browser `Notification` when
`document.hidden` (ask permission at launch time); title-bar count while active.

### 1.5 The log viewer lacks its basic affordances
`RunDetailPage.tsx:44-93`: no search, no wrap toggle, no copy; `break-all` chops paths
mid-token. The 5000-line ring buffer truncates silently (`sse.ts:3`), dropping exactly
the beginning of the log where errors live. After 5 failed reconnects the stream dies
permanently, signaled only by muted 12px "stream unavailable" with no Reconnect button.
Reconnects can duplicate the whole log (acknowledged in a comment). Tabbing away wipes
the buffer and restarts the stream.
**Fix:** filter box, wrap toggle, copy, "earlier output truncated — download full log"
sticky row, visible reconnect banner with a button, cache lines per run id so remounts
restore them. Make autoscroll scroll-aware (scrolling up pauses it, "Jump to latest" pill).

### 1.6 No elapsed time, duration or ETA anywhere
`started_at` / `completed_at` exist on the API and are never rendered. "Created 3 hours
ago" cannot distinguish "queued 3 h" from "running 3 h", and "is this stuck?" is
unanswerable. The progress bar renders a bare dash during the whole PENDING/SETUP phase
(often the longest part).
**Fix:** "Queued 2m · Running 1h 14m" live in the header, "Took 1h 22m" when terminal, a
Duration column in the list, indeterminate bar + phase name before `total` exists.

### 1.7 Create-run form: silent cache drop and no field-anchored validation
`run-form.ts:90` silently omits the cache when only one of key/dirs is filled, costing
hours of re-downloads. All validation is post-submit corner toasts; the env-var error can
name a field hidden inside the collapsed Advanced section. Workflow and config file are
blank free-text fields even though `RunListMeta.workflows/configfiles/git_refs` is
returned by the API and unused. Zero active backends renders a normal-looking form that
fails on submit.
**Fix:** validation error for half-filled cache; inline field errors with `aria-invalid`,
auto-expand Advanced, focus the field; comboboxes seeded from `meta.*`; explicit "no
backends configured" state with the launch button disabled.

### The first-session loop

### 1.8 Upload: modal-locked, no progress, no cancel, and the Tasks panel it opens is empty
`features/networks/dialogs.tsx:52` blocks closing while busy; the only feedback is an
indeterminate button spinner for what can be a multi-minute 2 GB upload. The Tasks tool
is revealed before the POST, but a task is only registered after the transfer completes,
so the just-revealed panel says "No tasks yet." for the whole upload. No size/type limits
stated anywhere (backend cap is 2000 MB). No drag-and-drop. Submit buttons are enabled
with nothing selected and silently do nothing.
**Fix:** upload progress via `xhr.upload.onprogress` driving the existing `ProgressBar`;
register the task before the request in an "Uploading" state; allow closing the dialog
with the upload continuing; AbortController cancel; state "NetCDF (.nc), up to 2 GB";
disable submit until valid; dropzone + full-window drop target.

### 1.9 A new report is a blank editor with an undocumented slash command
`create.ts:20` creates empty sections, the editor opens in live mode with no placeholder,
and the only way to add a chart is typing `/` at line start, documented nowhere. There is
no "+ Block" button; `BlockDialog` is reachable only from an existing block's hover
toolbar and is titled "Edit block" with no create path. New reports are all named "New
report".
**Fix:** editor placeholder ("Type / to add a chart, metric or section"), a "+ Block"
toolbar button, prompt for a name on create or auto-name from the attached network.

### 1.10 Tables view: no export or copy, all ~40 columns shown by default
No CSV/TSV export, no copy-row, anywhere in `TablesView.tsx`, for an app whose audience
lives in pandas/Excel. Default columns are everything, though the registry already
curates `spec.keyFields`. The name column scrolls away horizontally (no sticky left).
Prev/next-only paging over 480 pages. "Search…" placeholder doesn't say what it searches
and the no-match state has no clear button.
**Fix:** "Copy as CSV" + server-side filtered export; default hidden columns to
non-keyFields with a "Show all" toggle; sticky name column; page input + page-size
select; scoped search placeholder and a clear-search empty state.

### 1.11 No time-series view at all
Nothing renders `*_t` data outside report charts with "Per snapshot" enabled. For a
solved network, `generators_t.p` is the result.
**Fix (scoped):** sparkline/series panel in the Inspector for the selected element's
time-varying attributes.

---

## P2 — Discoverability and wayfinding

- **2.1 Preview tabs are unexplained.** Single click opens an italic preview tab that is
  replaced by the next click; reads as "it closed my tab". Tooltip on italic tabs
  ("Preview — double-click to keep") or a pin affordance. (`TabStrip.tsx:175`,
  `stores/tabs.ts:354-379`)
- **2.2 Keyboard shortcuts are undiscoverable.** Four bindings exist, no cheatsheet, no
  "Keyboard Shortcuts" command. VS Code users will press ⌘W and close the browser tab.
  Add a shortcuts dialog generated from `KEYS` + command list; bind ⌘W/⇧⌘T/⌘1/⌘2 with
  preventDefault. (`lib/keys.ts`)
- **2.3 The Inspector is invisible until an accidental click.** Right dock defaults
  closed; nothing says "click an element to inspect it". One-time hint on the map, or
  open the dock on first network open. (`stores/docks.ts:24-30`)
- **2.4 Map dead-ends for non-geographic networks.** "No usable bus coordinates" has no
  action, and map is the default view; the user doesn't know Tables exists. Add "View as
  tables" to the overlay and default to tables when geodata reports no coordinates.
  (`MapView.tsx:437-444`, `WorkspacePage.tsx:35-37`)
- **2.5 Injectors silently vanish above 2000 buses while the legend still offers the
  toggle.** The checkbox does nothing in cluster mode; users conclude the network has no
  generators. Disable the row with an explanation. (`MapView.tsx:267-280` vs `:460-478`)
- **2.6 Outline click yanks the user from Map to Tables** with no warning; the Outline
  never shows the selected row, only the component. (`OutlineTool.tsx:27-31`)
- **2.7 No graph traversal from the Inspector.** `bus0`/`bus1`/`carrier` render as dead
  text; the registry knows they are references (`spec.edge`, `spec.busRef`). Make them
  clickable, add "Show on map / in table". (`Inspector.tsx:77-83`)
- **2.8 Map: no "fit to network" control** after panning away; fitBounds runs once.
  (`MapView.tsx:282-285`)
- **2.9 Map click opens two redundant UIs** (popup + Inspector) that fall out of sync;
  stale popups linger after selection changes elsewhere. Make the popup a hover tooltip
  and let click own the Inspector. (`MapView.tsx:386-392`)
- **2.10 Layer toggles and legend state reset on every view switch.** Move into per-tab
  state (`useTabState`), which Tables already uses. (`MapView.tsx:122-129`)
- **2.11 `document.title` is never set.** Every browser tab reads "PyPSA App"; history and
  bookmarks are useless. Sync from the focused tab.
- **2.12 Moving tools between docks can strand them.** Empty rail makes ⌘B a silent no-op;
  no "Reset layout" command exists. Add one (palette + gear menu). (`stores/docks.ts`)
- **2.13 Tab strip gaps:** no reopen-closed-tab, no overflow menu when tabs scroll, no
  Close All / Close to the Right, identical labels for same-workflow runs, error tabs
  stuck titled "…". Run tabs show no status dot. (`TabStrip.tsx`)
- **2.14 Palette gaps:** reports are not jumpable (networks and runs are); items keyed by
  label collide on duplicate names (use command id); placeholder doesn't say what is
  searchable. (`CommandPalette.tsx:35-50`)
- **2.15 History noise:** every tab activation pushes a history entry; Back becomes an
  unpredictable tab-switch undo that can resurrect closed tabs. Replace instead of push
  on activation. (`stores/tabs.ts:225-231`)
- **2.16 No help surface.** After dismissing the dev banner (persisted forever), there is
  no docs/issue link anywhere. Add Help / Report an issue to the gear menu and palette.
- **2.17 Networks tool, attach dialog and palette silently truncate at 100 networks**, and
  the admin Users tab at 200, with no "showing N of M" and no search (Users has no
  pipeline at all while Networks/Runs admin tabs do). (`queries.ts:94-98,479-484`)

---

## P3 — Feedback, forms, consistency

- **3.1 Toast-only mutation errors, raw server strings.** Non-string details become
  `JSON.stringify` (FastAPI 422 arrays shown verbatim). Map status codes to human
  sentences with details behind a disclosure; inline errors for anything field- or
  dialog-scoped. (`client.ts:74-79`, `queries.ts:551-557`)
- **3.2 No retry on any failed query.** With `retry: 1` and no refetch-on-focus, a blip
  strands a view until the tab is reopened. Pass `refetch` into the error states and
  render a Retry button (the report block already has one; it's the only place).
  (`list-controls.tsx:294-300`, `query-client.ts:10`)
- **3.3 Success feedback is inconsistent.** `useUpdateNetwork` (visibility toggle!),
  `useSetRunVisibility`, `useSetUserRole`, `useCreateRun`, `useSaveReport` are silent
  while deletes toast. "Make public" is security-relevant and gives zero feedback;
  confirm private→public and toast with Undo. No optimistic updates anywhere, so even
  toggles wait for a round-trip. (`queries.ts:136-141,412-415,508-521`)
- **3.4 Confirm dialogs fire-and-forget.** The dialog closes while the mutation is in
  flight; failures land as a disconnected toast. Keep it open with a spinner until
  settled (`isPending` is already exposed). (`ConfirmDialog.tsx:42`)
- **3.5 Enter doesn't submit in 4 of 6 dialogs** (import URL, rename network, create run,
  block dialog). Wrap in `<form onSubmit>`. Rename network also lacks autoFocus and a
  Cancel button while the report rename does everything right; clearing the name silently
  reverts to the filename unexplained. (`dialogs.tsx:81-140`)
- **3.6 Silent no-op submits.** Upload/import buttons are enabled with nothing selected
  and do nothing on click. Disable until valid or show inline errors. (`dialogs.tsx:42-49`)
- **3.7 Naming drift.** Add/Upload/Import network (five variants across button, dialog
  title, submit, empty state, outline label); "Manage" gear menu; "Administration" vs
  "Admin"; sentence case vs Title Case vs raw lowercase API values (`public`, `admin`,
  `file missing`, `yes/no`); three nested levels all called "tabs". Pick one verb
  (Import), sentence case everywhere, run raw enums through the existing `humanize()`.
- **3.8 Run status vocabulary.** Badge says "Setup"/"Uploading" while the filter facet
  says "SETUP"/"UPLOADING"; four statuses share one color, so the narrow-dock dot cannot
  distinguish "setting up" from "finished"; CANCELLED looks like PENDING. One
  `RUN_STATUS_LABEL` map (Queued / Preparing / Running / Collecting results / …), distinct
  colors/glyphs, `aria-label` on the dot. (`status.tsx:9-36`)
- **3.9 Demo/read-only mode: disabled controls with no explanation.** The empty state's
  primary CTA is a dead disabled button; the only explanation is a footer footnote.
  Tooltip every `readOnly`-disabled control; also gate "New run" (currently NOT disabled
  on the Runs page and dock tool, unlike Networks) and the Admin page (not gated at all,
  and the demo user is seeded as admin). (`NetworksListPage.tsx:256`, `RunsTool.tsx:23`,
  `AdminPage.tsx`)
- **3.10 Admin polish:** role change is unconfirmed and silent (demote-to-pending locks a
  user out in one click); Approve is an unlabeled ✓ icon adjacent to Delete with no busy
  state; your own row offers actions the server rejects; no pending-users badge on the
  Admin entry, so approvals depend on email; pending users are found by scanning a Select
  in each row. Badge the count, sort pending first, text "Approve" button, disable own row.
- **3.11 Login polish:** wrong-password error is a transient bottom-right toast far from
  the centered card (inline it, `role="alert"`); no loading state on either sign-in path;
  providers fetch failure leaves a permanently blank card; OAuth drops the `?next=` deep
  link (password path honors it); pending-approval screen has no "Check again" and never
  mentions that admins were emailed. `/pending-approval` is redirected to by the backend
  but not declared as a route.
- **3.12 Tasks panel:** in-memory only, so a reload orphans a running 2 GB import
  invisibly (persist ids and resume polling); errors truncate to one unexpandable line;
  no per-task cancel or dismiss; the 30-min client timeout reports "failed" for tasks
  that may still succeed (say "we stopped tracking it" instead); finished tasks show no
  duration or result link.
- **3.13 Session expiry:** a 401 hard-navigates with no message; expiry is only
  discovered on the next write because `me` is cached 5 min with no focus revalidation.
  Show "Session expired — sign in to continue" and revalidate on focus.
- **3.14 localStorage is not user-namespaced or cleared on logout.** On a shared machine
  the next user sees the previous user's tab names (then 403s) and, if enabled, assistant
  history. Namespace persist keys by user id, clear `pypsa-*` on logout.
- **3.15 Network deletion doesn't mention dependent reports**, which then break to "…"
  chips and error blocks. Include the count (`useNetworkReports` exists). (`confirms.tsx`,
  `ReportPage.tsx:249-253`)
- **3.16 Chart config exposes raw API params as free text.** "Group by" and "Bus carrier"
  are unvalidated inputs though the app knows the valid values; width is a raw 0.1–1.0
  decimal; no preview and no Cancel in `BlockDialog`. Selects with escape hatch, a
  Full/Half/Third segmented control, live preview. (`BlockDialog.tsx:212-259`)
- **3.17 No units or field descriptions.** `v_nom 380`, `capital_cost 1.4e5` with no
  kV/MW/EUR anywhere; registry has no `unit`/`docs` fields. One registry addition,
  app-wide payoff in tables, inspector and popups. (`lib/registry/components.ts`)
- **3.18 Jargon at primary surfaces.** "Snakemake workflows launched on a backend" as the
  Runs page subtitle; "Set SNAKEDISPATCH_BACKENDS on the server" as user guidance; VS
  Code terms (Primary side bar / Panel / Outline) unexplained. One plain-language clause
  plus a Learn-more link each; consider renaming Outline to "Network structure".

---

## P4 — Accessibility and responsiveness

- **4.1 Focus ring fails contrast in light mode.** `--ring` is ~2.3:1 grey rendered at
  1px/50% opacity; keyboard users can't see where they are. Use primary or a dark
  neutral, ≥2px. (`index.css:30`, `button.tsx:7`)
- **4.2 FAILED/ERROR badge fails contrast in dark mode** (white on light red, ~2.4:1), on
  the badge that matters most. (`status.tsx:13-14`, `index.css:72`)
- **4.3 Color-only status** (see 3.8) plus no `aria-label` on the dot.
- **4.4 Clickable table rows are mouse-only** across list pages and TablesView (no
  tabIndex/Enter); `RunsTool` rows are focusable with `role="button"` but no key handler,
  which is worse than not focusable. Tab close button is invisible on keyboard focus
  (`opacity-0` without focus-visible). (`list-controls.tsx:308-314`, `RunsTool.tsx:81-85`,
  `TabStrip.tsx:186`)
- **4.5 Unlabeled icon buttons:** Inspector close, per-file download, all three row-menu
  triggers; assistant uses `title=` instead of `aria-label`. Map selection has no
  keyboard path (make Tables the documented accessible equivalent).
- **4.6 Drag-only interactions** (tool moves, tab reorder, splits) mostly lack keyboard
  alternatives beyond the right-click menu, which itself has no visible affordance. An
  editor-actions ⋯ button on the tab strip would cover both.
- **4.7 No narrow-viewport story at all.** Fixed 48px rail + min-width docks + 38%-wide
  absolutely-positioned command center collide below ~600px; a shared link opened on a
  phone is unusable with no hint. Below `md`, force docks closed into drawers. Admin
  tables have no responsive columns while Networks/Runs lists do. `RunsTool` is the one
  component doing container queries right; extend the pattern to the other dock tools.
- **4.8 Loading-state consistency:** dock tools render "Loading…" styled identically to
  their empty state; skeletons don't match row shape (layout shift); no spinner delay so
  warm-cache renders strobe (8 chart spinners per report). One `<Spinner delay>` and
  per-column skeletons.

---

## Explicitly good (keep, and extend the patterns)

- Deleted-resource handling: tabs closed everywhere from the mutation, explicit
  "unavailable → Close tab" screens instead of eternal spinners.
- Empty-vs-error discipline (`list-rows.tsx` "a dead backend never reads as nothing
  here yet"), `filteredEmpty` with Clear filters, the map's three distinct empty states.
- Centralized confirm dialogs (`stores/dialogs.ts` + `AppDialogs`) with careful copy
  ("Keep running" as the cancel label). Reports skipping it is the anomaly (0.2).
- Persistence with defensive rehydration (`tabs.ts mergePersistedGroups`,
  `docks.ts normalize`); per-tab state slots that make split views and reloads coherent.
- Registry-driven consistency: carrier colors identical across map/table/inspector/
  charts, grouped column menus, key fields.
- `stat-batcher.ts` (12 chart mounts → 1 backend task), report conflict detection,
  server-computed permission set driving the UI, open-redirect-safe `next` handling,
  the assistant correctly hidden behind a flag, print-as-reading-view for reports.
- Auto-reveal restraint: Tasks reveals only on the first task; Inspector only on a real
  row selection.
