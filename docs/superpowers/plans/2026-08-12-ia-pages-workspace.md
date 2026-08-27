# Pages + Scoped Workspace IA Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the app-wide VS Code IDE shell with a conventional web-app IA — routed list/detail pages plus a sidebar — and confine the tabbed editor shell to a single `/workspace` section that holds only networks and reports.

**Architecture:** Today one catch-all route renders a `Workbench`; every surface (even list views) is a tab in a zustand tab store, the URL is a projection of the focused tab, and the sidebar is a dockable tool system. The target: `App.tsx` gains a real route table under an `AppShell` (fixed nav sidebar + `<Outlet/>`). Networks/Runs/Reports lists, Run detail, Report detail, Settings and Admin become ordinary routed pages with browser-back semantics. The tab store shrinks to two kinds (`network`, `report`) and its URL grammar moves under `/workspace/...`; `UrlSync` mounts only inside the workspace route. The dock/tool system (ActivityBar, Dock, ToolChrome, docks store, tools registry, per-entity sidebar tools), StatusBar, TitleBar and preview tabs are deleted. The workspace keeps what earns IDE complexity: editor groups with split view, drag-reorder, an Outline panel (left) and Inspector/Assistant panel (right).

**Tech Stack:** React 19, react-router v7 (declarative `<Routes>`), zustand + persist, TanStack Query, react-resizable-panels, shadcn/ui + Tailwind 4, vitest + @testing-library/react.

## Global Constraints

- Work happens on branch `feat/ia-pages-workspace` off `main`. The intermediate commits must compile and pass `vitest run`, but full runtime navigation is only restored at Task 4 — noted per task.
- NEVER `git push`. No Claude co-author lines in commits. Conventional commit messages.
- `npm run check` (route-tree noop + `tsc -b`) must pass at every commit; `npm run lint` and `npx vitest run` at every commit.
- All frontend commands run from `frontend/app/`.
- Comments short and precise; never join clauses with a dash, semicolon, or colon.
- No relative imports beyond a feature's own directory (project uses `@/` alias); match existing file style.
- Deleted concepts must leave no dangling code: after Task 9, `grep -rn "docks\|ActivityBar\|ToolChrome\|revealTool\|toggleDock\|preview" src/` must only hit legitimate uses (e.g. Base UI internals, "preview" words in report editor copy).

## Design Decisions (spec)

**Route table** (all auth-gated except `/login`):

| Path | Surface |
|---|---|
| `/login` | LoginPage (unchanged) |
| `/` | redirect → `/networks` |
| `/networks` | NetworksListPage (routed page) |
| `/networks/:networkId` | legacy redirect → `/workspace/networks/:networkId` (search preserved) |
| `/runs` | RunsListPage |
| `/runs/:runId?tab=logs\|workflow\|outputs\|config` | RunDetailPage (routed page, sub-tabs via search param) |
| `/reports` | ReportsListPage |
| `/reports/:reportId` | ReportPage (routed page) |
| `/workspace` | WorkspaceShell, empty state or focused tab (URL canonicalized by UrlSync) |
| `/workspace/networks/:id?view=map\|tables&component=&row=` | network tab projection |
| `/workspace/reports/:id` | report tab projection |
| `/settings` | SettingsPage |
| `/admin` | redirect → `/admin/users` |
| `/admin/:resource` | AdminPage (resource from route param) |
| `*` | NotFoundPage |

**Sidebar** (`AppShell` left rail, collapsible to icons via mod+B, state persisted):
brand + version → palette search button → nav items Networks / Runs (active-count badge, alert dot on failures) / Reports → "Workspace" section: header links to `/workspace`, below it the open workspace tabs (icon + name + close button, click navigates + activates) → footer: Tasks indicator (popover with TasksTool content, badge, auto-opens on first task), Settings, Admin (gated on `canAdminister`), theme + account menu (moved from ActivityBar).

**Workspace tab store:** kinds `network` and `report` only. No preview tabs (their only entry points — single-click list rows and sidebar tools — are gone; tabs are always deliberate). Persist version 4; old persisted entries of removed kinds are dropped by the existing `isEntry` filter. Empty default group (no networks-list tab exists anymore).

**Dual-surface report:** report body extracted to `ReportView({ reportId })`. `/reports/:reportId` wraps it with `useParams` (unavailable state links back to `/reports`). The workspace `report` tab kind wraps it with `useTabEntry` (unavailable state closes the tab). Networks-side authoring stays possible via ReportsMenu in the workspace tab strip.

**Runs:** pages only, never workspace tabs. Run detail keeps its internal Logs/Workflow/Outputs/Config `Tabs` driven by `?tab=`.

**Deleted:** ActivityBar, Dock, ToolChrome, use-tool-drop, docks store, tool-chrome store, tools registry + types, NetworksTool, ReportsTool, RunsTool, InspectorTool wrapper, StatusBar, TitleBar, Workbench, preview-tab machinery, dock-related commands, dock tests.

**Kept in workspace:** editor groups (max 2, split right, drag between groups), TabStrip (+ ReportsMenu + ViewSwitcher + new panel toggle buttons at right edge), Outline panel (network-only, from OutlineTool), Inspector panel (+ Assistant when `VITE_ASSISTANT=1`), resizable panels with persisted layout.

**Keys:** `KEYS = { palette, sidebar: mod+B, inspector: mod+alt+B }`. mod+J dies with the bottom dock.

**List state:** `useListState` rewritten on `useSearchParams` (search, offset, sort, facets live in the URL — shareable, back-button-friendly) + `localStorage` for hidden columns (device preference). The `useTabState`-backed version dies with list tabs.

---

### Task 1: Narrow the tab store to the workspace grammar

**Files:**
- Modify: `frontend/app/src/stores/tabs.ts`
- Modify: `frontend/app/src/stores/tabs.test.ts`, `frontend/app/src/stores/tabs.split.test.ts`
- Modify (compile-only fixes): `frontend/app/src/components/shell/TabStrip.tsx`, `EditorGroup.tsx`, `editor-content.ts`, `NotFound.tsx`, `EmptyEditor` in `EditorGroup.tsx`

**Interfaces:**
- Produces: `TabDescriptor = { kind: "network"; networkId: string } | { kind: "report"; reportId: string }`; `tabPath(entry)` → `/workspace/networks/:id?view=…` or `/workspace/reports/:id`; `resolveTab(pathname, search)` matching only those two patterns; `projectLocation()` → `"/workspace"` when empty; `TabEntry` loses `preview`; `open(desc, opts?: { groupId?: string })` loses the preview option; persist `version: 4`.
- Consumes: nothing new.

- [ ] **Step 1: Write the failing tests.** Rewrite `tabs.test.ts` cases for the new grammar:

```ts
expect(tabPath({ key: "network:n1", desc: { kind: "network", networkId: "n1" }, state: { view: "tables" } }))
  .toBe("/workspace/networks/n1?view=tables")
expect(tabPath({ key: "report:r1", desc: { kind: "report", reportId: "r1" }, state: {} }))
  .toBe("/workspace/reports/r1")
expect(resolveTab("/workspace/networks/n1", "?view=tables&component=Bus"))
  .toEqual({ desc: { kind: "network", networkId: "n1" }, addressable: { view: "tables", component: "Bus", row: null } })
expect(resolveTab("/networks")).toBeNull()
expect(resolveTab("/runs/abc")).toBeNull()
expect(resolveTab("/workspace")).toBeNull()
// persisted v3 entries of removed kinds are dropped, network/report survive
const merged = mergePersistedGroups({ groups: [{ id: "g1", entries: [
  { key: "runs", desc: { kind: "runs" }, state: {} },
  { key: "network:n1", desc: { kind: "network", networkId: "n1" }, state: {} },
], activeKey: "runs" }], focusedGroupId: "g1" })
expect(merged.groups[0].entries.map((e) => e.key)).toEqual(["network:n1"])
// empty default
expect(projectLocation({ groups: [{ id: "g1", entries: [], activeKey: null }], focusedGroupId: "g1" })).toBe("/workspace")
```

- [ ] **Step 2: Run to verify failure** — `npx vitest run src/stores/tabs.test.ts` fails on grammar.
- [ ] **Step 3: Implement.** In `tabs.ts`: shrink `TabDescriptor`, `PUSH_FIELDS` (`network: ["view"]`, `report: []`), `tabKey`; rewrite `tabPath`/`resolveTab` for `/workspace/...`; `projectLocation` returns `"/workspace"` when no entry; delete `preview` from `TabEntry`, the preview slot logic in `open`, the pin logic in `setTabState`, and the `preview` option type; `defaultGroups` returns one empty group; persist `version: 4` (migrate stays `() => defaultGroups()` for pre-4 junk, `merge` unchanged). Keep groups/split/move/sync logic untouched. Remove `AddressableField` members `subTab`/`resource`.
- [ ] **Step 4: Compile-fix dependents without changing behavior yet.** `TabStrip.tsx`: shrink `ICONS`/`Title` to the two kinds, drop italic preview styling and the `onDoubleClick` pin. `editor-content.ts`: `TAB_CONTENT` keeps only `network` and `report`. `EditorGroup.tsx` `EmptyEditor`: replace `openTab({ kind: "networks" })` with a `<Link to="/networks">Browse networks</Link>`. `NotFound.tsx`: same replacement. Leave `Workbench`/`UrlSync`/list pages broken references for later tasks only if they no longer compile — where they reference removed kinds (`openTab({kind:"runs"})` etc.), stub with `// TODO(Task N)` is forbidden; instead convert those call sites to `useNavigate()`/`<Link>` in this task (small mechanical edits in `NetworksListPage`, `RunsListPage`, `ReportsListPage`, `RunDetailPage` OutputsTab, `AdminPage`, `commands.ts`, `use-run-notices.ts`, `create.ts`, `features/networks/dialogs.tsx`, `OutlineTool.tsx`, `StatusBar.tsx`) — navigation targets per the route table. The old `Workbench` still mounts them, so the app is degraded (URLs render in-tab as NotFound) until Task 4; tests and tsc stay green.
- [ ] **Step 5: Verify** — `npm run check && npx vitest run && npm run lint`.
- [ ] **Step 6: Commit** — `refactor(frontend): scope tab store to workspace kinds and URL grammar`.

### Task 2: List state moves to the URL

**Files:**
- Rewrite: `frontend/app/src/stores/use-list-state.ts`
- Rewrite: `frontend/app/src/stores/use-list-state.test.tsx`

**Interfaces:**
- Produces: same hook shape as today — `useListState(storageKey, columns, defaults)` returning `{ list, setList, params, visibleColumns, toggleSort, filtered, clearFilters }` — but backed by `useSearchParams` (keys `q`, `offset`, `sort`, `dir`, one repeated param per facet name) and `localStorage["pypsa-cols-" + storageKey]` for `hiddenCols`. `useOffsetGuard` unchanged. Defaults are omitted from the URL so a clean visit has a clean address bar; `setList` uses `setSearchParams(next, { replace: true })` for refinements.
- Consumes: react-router `useSearchParams`.

- [ ] **Step 1: Write failing tests** with `MemoryRouter` — initial defaults produce empty search string; `setList({ search: "wind" })` writes `?q=wind`; `toggleSort` cycles `sort`/`dir`; facet arrays round-trip via repeated params; `clearFilters` empties the URL; `hiddenCols` persists to localStorage and never appears in the URL.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement** (drop the `useTabState` import entirely; parse/serialize helpers local to the file; debounce of search stays).
- [ ] **Step 4: Verify** targeted tests, then `npm run check && npx vitest run && npm run lint` (list pages already call the same API).
- [ ] **Step 5: Commit** — `refactor(frontend): list filters and paging live in the URL`.

### Task 3: AppShell, Sidebar, and the route table

**Files:**
- Create: `frontend/app/src/components/shell/AppShell.tsx`, `frontend/app/src/components/shell/Sidebar.tsx`, `frontend/app/src/components/shell/TasksPopover.tsx`, `frontend/app/src/components/shell/NotFoundPage.tsx`
- Create: `frontend/app/src/stores/shell.ts` (persisted `{ sidebarCollapsed, toggleSidebar }`)
- Modify: `frontend/app/src/App.tsx`, `frontend/app/src/lib/keys.ts`
- Test: `frontend/app/src/App.test.tsx` (new, route smoke tests)

**Interfaces:**
- Produces: `AppShell` renders DevBanner, Sidebar, `<Outlet/>`, `AppDialogs`, mounts `useRunCompletionNotices(runsEnabled)`, handles mod+B. `Sidebar` consumes `useTabStore` (workspace section), `useActiveRunCount`, `useActiveTaskCount`, `useAuth`. Route table exactly as the spec, with `RootLayout`'s auth gating moved into `AppShell`'s parent element (`RequireAuth` wrapper keeping Splash/Unreachable/PendingApproval).
- Consumes: Task 1's `tabPath` for workspace tab links; `TasksTool` content reused inside `TasksPopover`.

- [ ] **Step 1: Write failing route tests** (`App.test.tsx` with MemoryRouter over the extracted route element or via `createRoutes()` export): `/` redirects to `/networks`; `/networks/n1?view=tables` redirects to `/workspace/networks/n1?view=tables`; `/admin` redirects to `/admin/users`; unknown path renders NotFoundPage. Mock auth as authenticated.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement.** `App.tsx`: keep providers; replace the `*` catch-all with the table (lazy page imports). Legacy redirect component:

```tsx
function LegacyNetworkRedirect() {
  const { networkId } = useParams()
  const { search } = useLocation()
  return <Navigate to={`/workspace/networks/${networkId}${search}`} replace />
}
```

`Sidebar.tsx`: nav via `<NavLink>` with active styling; workspace section lists `useTabStore((s) => s.groups)` entries flat (unique by key, first group wins), row click `navigate(tabPath(entry))`, close button `closeEverywhere(entry.desc)`; runs badge from `useActiveRunCount`; footer per spec (theme + account dropdown content moved from `ActivityBar.tsx`'s Manage/account menus, version line from StatusBar). `TasksPopover`: badge button + Popover rendering the existing `TasksTool` component; auto-open once when active tasks go 0→n (port the `hadTasks` ref logic from Workbench). `keys.ts`: new shape. Old `Workbench` route is gone — app now runs the new IA with pages still being former tab-content components (they render fine standalone since Task 1 removed tab-context reads from them only where converted; `RunDetailPage`/`ReportPage`/`WorkspacePage` conversions land in Tasks 4–6, so mount placeholders NOT allowed — instead wire `/workspace/*` to a minimal `WorkspaceShell` stub only if Task 6 hasn't landed; to avoid that, Tasks 4–6 may be executed before flipping `App.tsx` — the executor should implement Task 3 files but flip the route table as the LAST step of Task 6 if runtime breakage matters; commits stay compile-green either way).
- [ ] **Step 4: Verify** — `npm run check && npx vitest run && npm run lint`.
- [ ] **Step 5: Commit** — `feat(frontend): app shell with nav sidebar and routed page table`.

### Task 4: Run detail becomes a routed page

**Files:**
- Modify: `frontend/app/src/features/runs/RunDetailPage.tsx`, `frontend/app/src/features/runs/RunDetailPage.test.tsx`
- Modify: `frontend/app/src/components/UnavailableTab.tsx` → rename export file to `frontend/app/src/components/Unavailable.tsx`

**Interfaces:**
- Produces: `Unavailable({ title, message, action })` generic (icon + text + caller-supplied action node); `UnavailableTab` kept as a thin wrapper passing a Close-tab button (workspace use); pages pass a back-link. `RunDetailPage` reads `useParams().runId` + `useSearchParams()` for `tab` (replace-style updates), drops `useTabEntry`/`useTabField`, gains a slim breadcrumb header row (`Runs /` link + workflow name).
- Consumes: route `/runs/:runId` from Task 3.

- [ ] **Step 1: Update the test first** — mount via `MemoryRouter initialEntries={["/runs/r1?tab=outputs"]}` + `Routes`, assert outputs tab active, assert unavailable state renders a link to `/runs` when the query errors with no data.
- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement** — params/searchParams, `setTab` writes `setSearchParams({ tab }, { replace: true })` omitting `logs` default; OutputsTab "Open" already navigates (Task 1) to `/workspace/networks/:id`.
- [ ] **Step 4: Verify** — targeted vitest, then full check/lint/tests.
- [ ] **Step 5: Commit** — `refactor(frontend): run detail is a routed page`.

### Task 5: Report gets a page surface and a workspace surface

**Files:**
- Create: `frontend/app/src/features/reports/ReportView.tsx` (body extracted from ReportPage, prop `reportId: string`, prop `unavailable: (error) => ReactNode`)
- Rewrite: `frontend/app/src/features/reports/ReportPage.tsx` (route wrapper, `useParams`)
- Create: `frontend/app/src/features/reports/ReportTab.tsx` (workspace wrapper, `useTabEntry`) and point `TAB_CONTENT.report` at it
- Modify: `frontend/app/src/features/reports/create.ts` (returns the created report, no navigation), call sites: ReportsListPage (`navigate(\`/reports/${report.id}\`)`), commands.ts (workspace ctx → `openInWorkspace`, else navigate), ReportsMenu (opens workspace tab, unchanged behavior)

**Interfaces:**
- Produces: `createReport(networkIds?, name?) => Promise<ReportResponse | undefined>`; `ReportView` with no tab-context imports.
- Consumes: `Unavailable` from Task 4; `useOpenInWorkspace` from Task 6 (commands.ts wiring may land in Task 7 if ordering demands).

- [ ] **Step 1–5:** Extract mechanically (the component already takes everything from `reportId`), wire wrappers, update `create.ts` callers, run full check/lint/tests, commit `refactor(frontend): report renders as page and as workspace tab`.

### Task 6: WorkspaceShell

**Files:**
- Create: `frontend/app/src/features/workspace/WorkspaceShell.tsx`, `frontend/app/src/features/workspace/OutlinePanel.tsx` (from OutlineTool, network-only), `frontend/app/src/features/workspace/open.ts`
- Delete: `frontend/app/src/features/outline/OutlineTool.tsx`, `frontend/app/src/features/workspace/InspectorTool.tsx`
- Modify: `frontend/app/src/components/shell/UrlSync.tsx` (root projection is `/workspace`), `EditorArea.tsx` (notFound check against `/workspace`), `TabStrip.tsx` (panel toggle buttons at right edge), `frontend/app/src/App.tsx` (wire `/workspace/*` route, final flip)

**Interfaces:**
- Produces: `WorkspaceShell` = `UrlSync` + horizontal panels `[OutlinePanel | EditorArea | InspectorPanel(Inspector + AssistantTool when enabled)]` with persisted layout (`localStorage` keys `pypsa-workspace-h`), panel visibility in a small local zustand or component state persisted alongside, mod+alt+B toggles inspector; empty state (no tabs): centered hint with palette shortcut, `<Link to="/networks">` and an "Open network" button opening the palette. `useOpenInWorkspace(): (desc: TabDescriptor) => void`:

```ts
export function useOpenInWorkspace() {
  const navigate = useNavigate()
  return useCallback((desc: TabDescriptor) => {
    openTab(desc)
    navigate(projectLocation(useTabStore.getState()))
  }, [navigate])
}
```

- Consumes: Task 1 store, Task 3 shell.

- [ ] **Steps:** move Outline (drop RunOutline and `revealTool`, empty state links to `/networks`); build shell; scope UrlSync (`pathname === "/workspace"` is the empty projection, absorbed like `/` today); NetworksListPage row click → `useOpenInWorkspace({ kind: "network", networkId })`; `features/networks/dialogs.tsx` upload success → same; flip the route table live; full check/lint/tests; commit `feat(frontend): workspace shell scoped under /workspace`.

### Task 7: Command palette rebuilt for the new IA

**Files:**
- Modify: `frontend/app/src/components/palette/commands.ts`, `CommandPalette.tsx`
- Modify: `frontend/app/src/features/admin/AdminPage.tsx` (resource from `useParams`, sub-nav via `navigate`)

**Interfaces:**
- Produces: `CommandCtx` gains `navigate: NavigateFunction` and `inWorkspace: boolean` (from `useLocation().pathname.startsWith("/workspace")`); Navigation commands call `navigate("/networks")` etc.; Editor and View(map/tables) groups `enabled` only `inWorkspace`; dock/tool/panel commands replaced by two: toggle sidebar, toggle inspector; `networkCommands` open via `openInWorkspace`; `runCommands` navigate to `/runs/:id`.
- Consumes: Task 6 `useOpenInWorkspace`.

- [ ] **Steps:** rewrite, verify palette opens everywhere and workspace commands hide on pages, full check/lint/tests, commit `refactor(frontend): palette commands target routes and workspace`.

### Task 8: Delete the dock and tool system

**Files:**
- Delete: `components/shell/ActivityBar.tsx`, `Dock.tsx`, `ToolChrome.tsx`, `use-tool-drop.ts`, `StatusBar.tsx`, `TitleBar.tsx`, `Workbench.tsx`, `dock-derivation.test.tsx`; `stores/docks.ts`, `stores/docks.test.ts`, `stores/tool-chrome.ts`; `src/tools/` (registry + types); `features/networks/NetworksTool.tsx`, `features/reports/ReportsTool.tsx`, `features/runs/RunsTool.tsx`
- Modify: `components/shell/use-edge-drag.ts` (trim `useHoverDropTarget` if only tool drops used it), `drop-resolvers.test.ts` (trim tool cases), `stores/tabs.ts` docstring

- [ ] **Steps:** delete, sweep `grep -rn "docks\|/tools/\|ActivityBar\|StatusBar\|TitleBar\|Workbench\|revealTool\|toggleDock\|ToolChrome" src/` to zero real hits, full check/lint/tests, commit `refactor(frontend): remove dockable tool system and IDE chrome`.

### Task 9: Verification, docs, polish

- [ ] `npm run check && npm run lint && npx vitest run && npm run build` all green.
- [ ] Manual smoke via `npm run dev` + backend: `/` → networks list; open network lands in `/workspace/...`; split still works; back button walks pages; legacy `/networks/:id` link redirects; sidebar workspace section lists and closes tabs; run completion toast navigates; report page prints.
- [ ] Update `CLAUDE.md` frontend section ("The network detail page is an IDE-shell workspace" → describes pages + `/workspace`).
- [ ] `pre-commit run --files <changed>` clean. Commit `docs: describe pages + workspace IA`.
