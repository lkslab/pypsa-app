# Frontend code review — action items

Full-codebase review of `frontend/app/src` (2026-07-31, ~7.7k LoC hand-written, excluding
generated `lib/api/schema.d.ts` and the shadcn `components/ui/` primitives).

Overall verdict up front: the codebase is in good shape. The core architecture — URL as
the single source of truth, a zustand tab store that mirrors it (`stores/tabs.ts`), typed
API access via openapi-fetch, feature-folder layout — is sound and well-commented, and
should be kept as the foundation. The items below are ordered by priority: P1 is
correctness, P2 is structural cleanup that pays off before more features land on top, P3
is performance, P4 is hygiene. Each item states the problem and a concrete way to tackle
it. Items are independent unless noted.

---

## P1 — Correctness

### 1.1 `useIsDark` does not react to OS theme changes
**Files:** `src/stores/theme.ts:43`, consumers `features/analytics/EChart.tsx`,
`features/analytics/PlotlyChart.tsx`, `features/map/MapView.tsx`

**Problem:** `useIsDark()` derives darkness from the stored `theme` value only. When
`theme === "system"` and the OS scheme flips, the module-level `matchMedia` listener
toggles the `.dark` class on `<html>`, but no store state changes — so React components
using `useIsDark` (charts, map basemap) never re-render. Result: CSS flips to dark while
ECharts/Plotly/MapLibre stay light until some unrelated re-render.

**Fix:** Make the resolved boolean part of the store. Add `isDark: boolean` to
`useThemeStore`, set it inside `apply()` (which is already called both on `setTheme` and
from the `matchMedia` listener). `useIsDark` becomes `useThemeStore((s) => s.isDark)`.
Delete the standalone `resolveDark` call sites where the store value can be used
(`ActivityBar.tsx:76`, `commands.ts:137`).

### 1.2 Open redirect via `?next=` on login
**Files:** `src/features/auth/LoginPage.tsx:16,37`, also `src/App.tsx:63`,
`src/lib/api/client.ts:50`

**Problem:** `next` is taken verbatim from the query string and passed to
`window.location.assign(next)` (password flow) and `<Navigate to={next}>`. A crafted link
`/login?next=https://evil.example` sends a freshly logged-in user to an attacker page.
`Navigate` is less exploitable but `location.assign` is a textbook open redirect.

**Fix:** One helper, used at both read sites:
`const safeNext = next.startsWith("/") && !next.startsWith("//") ? next : "/"`.
The two *writers* of `next` (App.tsx, client.ts) already produce safe values; only the
reader needs to distrust the URL.

### 1.3 "saved locally" indicator never appears (ref used as render state)
**File:** `src/features/analytics/AnalyticsView.tsx:134,362`

**Problem:** `localOnlyRef.current` is rendered in JSX. Mutating a ref does not trigger a
re-render, so when the first server save fails the "saved locally" hint only shows up
after some unrelated state change. Adjacent issue: the 800 ms save debounce
(`saveTimerRef`) is not flushed on unmount — closing the tab right after a layout tweak
silently drops the change.

**Fix:** Make `localOnly` a `useState`. Extract the whole load/persist block
(init-from-server → localStorage fallback → debounced PUT with local fallback) into a
`useReportsPersistence(networkId)` hook in `features/analytics/`; flush the pending timer
in the hook's cleanup. This also slims AnalyticsView (431 lines) down to layout + dialogs.
See also item 2.6.

### 1.4 `runTask` can poll forever and cannot be cancelled
**File:** `src/lib/api/tasks.ts:38-75`

**Problem:** The poll loop has no upper bound. If the backend loses a task (state stays
`PENDING` forever) or the status endpoint keeps erroring (`continue` on every failure),
the loop spins for the lifetime of the page, and the Tasks panel shows an eternal
spinner. There is also no way to abort from the UI.

**Fix:** Add a deadline (e.g. 30 min default, parameter for longer tasks) after which the
task is marked `FAILURE` with "timed out waiting for result", and cap consecutive poll
failures (e.g. 10) with a distinct message. Cancellation (AbortSignal wired to a cancel
button in `TaskProgress`) is a natural follow-up but can be a separate item.

### 1.5 Inspector row lookup fails for common names
**File:** `src/features/workspace/Inspector.tsx:40-51`

**Problem:** The inspector fetches the component table with
`{ search: selection.id, limit: 100 }` and then exact-matches the row in
`data.index`. `search` is a substring filter: selecting a bus literally named `"1"` in a
network with >100 buses containing `"1"` can push the exact row out of the first 100 —
"Element not found" for an element that exists.

**Fix (preferred, backend):** Add an exact-match query param to the component endpoint
(e.g. `name_eq=`) and use it here with `limit: 1`. **Frontend-only fallback:** keep the
search but treat "not in first page" as a retriable state and note the limitation. This
should be fixed properly — the inspector is a core surface.

### 1.6 `failed` badge only reflects the newest run
**File:** `src/lib/api/queries.ts:206-213`

**Problem:** `useActiveRunCount` reports `failed: ["FAILED","ERROR"].includes(runs[0]?.status)`.
A run that fails while a newer run is in flight (or after any newer successful run) never
triggers the red badge. The semantics "did the most recent run fail" are surprising for
an alert indicator and undocumented.

**Fix:** Decide the intended semantics and encode them. Reasonable choice: badge shows
failures the user hasn't looked at yet — track `lastSeenRunsAt` in the shell store, set it
when the runs panel/viewlet is opened, and flag any `FAILED/ERROR` run with
`created_at > lastSeenRunsAt`. If that's too much, at least rename the field
(`latestRunFailed`) and comment the choice.

### 1.7 Geodata cache never invalidates on network change
**File:** `src/features/map/geodata.ts:226-234`

**Problem:** The query key is `["geodata", networkId]` but the build closure captures
`counts` from the current network response. If a network's contents change server-side
(re-import, post-run update), the map serves stale geometry for up to `staleTime`
(5 min) — and the closure/key mismatch means a changed `counts` doesn't refetch at all
until then.

**Fix:** Include a version marker in the key: `["geodata", networkId, network.updated_at]`
(or hash of `components_count` if no timestamp exists). Cheap and removes the
closure-vs-key mismatch.

---

## P2 — Structure and duplication

These are the "clean foundation" items: none change behavior, all reduce the number of
places a future change has to touch.

### 2.1 The networks list is fetched under three different query keys
**Files:** `src/components/shell/TabStrip.tsx:46` (`{limit:100}`),
`src/components/shell/SideBar.tsx:214` (`{limit:100, sort_by, sort_dir}`),
`src/components/palette/CommandPalette.tsx:29` (`{limit:50, sort_by, sort_dir}`)

**Problem:** `useNetworks(params)` keys the cache by the whole params object, so these
three surfaces each fire their own request for what is conceptually the same list. Same
pattern is emerging for runs (palette + viewlet share a key today only because the params
happen to match — see the comment in CommandPalette.tsx:30, which is load-bearing and
fragile).

**Fix:** Add canonical hooks in `queries.ts`:
`useNetworkList()` and `useRunList()` with fixed params (newest-first, one limit), used by
every "give me the recent items" surface. Keep parameterized `useNetworks/useRuns` only
for the hub table and the runs panel, which genuinely filter/paginate. This turns the
accidental cache-sharing into a guarantee.

### 2.2 Column-grouping logic duplicated
**Files:** `src/features/workspace/Inspector.tsx:63-72`,
`src/features/tables/TablesView.tsx:99-111`

**Problem:** Both build `[group, presentFields][]` from `spec.fieldGroups` + a live column
list, with the identical "Other" remainder handling, written twice.

**Fix:** `groupColumns(spec: ComponentSpec, columns: string[]): [string, string[]][]` in
`lib/registry/components.ts`, used by both.

### 2.3 Cell value rendering duplicated
**Files:** `src/features/tables/TablesView.tsx:26-62` (`Cell`),
`src/features/workspace/Inspector.tsx:18-37` (`FieldValue`)

**Problem:** Two near-identical components render null-dash / bool-check / carrier-dot /
formatted-number. They already diverge slightly (icon sizes, `int` handling) for no
reason.

**Fix:** One `ValueCell` component (e.g. `lib/registry/ValueCell.tsx` or a new
`components/data/` folder) with a `size` prop if the visual difference matters. The map
popup (`MapView.tsx buildPopupContent`) intentionally stays separate — it builds raw DOM
for MapLibre.

### 2.4 Run status colors defined twice
**Files:** `src/features/runs/status.tsx:5-14` (badge styles),
`src/components/shell/SideBar.tsx:235-244` (`RUN_DOT`)

**Problem:** Two independent status→color maps; a new status (or a color tweak) must be
made twice, and they already disagree in shade.

**Fix:** `status.tsx` becomes the single source: export a `RunStatusDot` component (or a
`STATUS_DOT` map) next to `RunStatusBadge`, import it in SideBar.

### 2.5 Mutations re-implemented ad hoc at call sites
**Files:** `src/features/home/HomePage.tsx:134-146` (`toggleVisibility` — bypasses the
existing `useUpdateNetwork`), `src/features/runs/RunDetailPage.tsx:254-288` (cancel /
delete / visibility as inline `try { unwrap(await api...) } catch { showApiError }`),
`src/features/runs/RunsPanel.tsx:72-81` (cancel again), `AdminPage.tsx` (see 2.7)

**Problem:** The "call endpoint, toast, invalidate, showApiError" pattern is copy-pasted
~8 times with small inconsistencies (some toast, some don't; some invalidate `["runs"]`,
some `["run", id]`). `queries.ts` already demonstrates the right shape
(`useDeleteNetwork`).

**Fix:** Move each repeated mutation into `queries.ts` as a `useMutation` hook
(`useCancelRun`, `useDeleteRun`, `useUpdateRun`, and make HomePage use the existing
`useUpdateNetwork`). Call sites shrink to `cancelRun.mutate(id)`.

### 2.6 AnalyticsView owns too much
**File:** `src/features/analytics/AnalyticsView.tsx` (431 lines)

**Problem:** One component: persistence (server + localStorage + debounce), reports CRUD,
grid-layout bookkeeping, card CRUD, two dialogs, tab strip UI. Every future analytics
feature lands in this file.

**Fix:** Split along the seams that already exist: `useReportsPersistence` (item 1.3),
a `useReportActions(payload, update)` for the CRUD callbacks, and keep the component as
layout. No new abstractions — just moving existing functions into hooks/files.

### 2.7 AdminPage: four hand-rolled copies of the same table
**File:** `src/features/admin/AdminPage.tsx` (334 lines)

**Problem:** Users/Networks/Runs/Backends tabs each repeat query + delete-mutation +
loading spinner + `<Table>` scaffolding. Only the columns and row actions differ.

**Fix:** Middle-ground, not a full generic table: extract
`useAdminList(resource)` and `useAdminDelete(resource)` hooks plus one `AdminTable`
component taking `{columns: {header, cell}[]‚ rows}`. Halves the file. A fully generic
resource framework is *not* warranted at four resources.

### 2.8 Pagination and sortable-header UI duplicated
**Files:** `src/features/home/HomePage.tsx:120-132,308-336`,
`src/features/tables/TablesView.tsx:115-123,187-211`

**Problem:** Same prev/next + "page X / Y" cluster and same sort-toggle-with-arrow logic
written twice, with slightly different sort-cycling behavior (Home: asc↔desc; Tables:
asc→desc→off). The behavioral difference is fine; the rendering duplication is not.

**Fix:** Small shared `Pager({offset, pageSize, total, onOffset})` and
`SortButton({active, dir, onToggle, children})` in `components/`. Keep each view's
sort-cycle policy at the call site.

### 2.9 Four spinner components
**Files:** `App.tsx:25` (`Splash`), `components/shell/Workbench.tsx:44` (`Fallback`),
`features/workspace/WorkspacePage.tsx:12` (`ViewFallback`), plus inline copies in
ChartCard, TablesView, MapView, AdminPage.

**Fix:** One `CenteredSpinner` in `components/`, delete the rest. Trivial, do it
alongside any other touch of these files.

### 2.10 Per-tab state is stringly typed
**File:** `src/stores/tabs.ts:21` (`state: Record<string, unknown>`), casts at
`TabStrip.tsx:206` (`state.view as WorkspaceView`), `tabPath` string coercions.

**Problem:** Every read of tab state needs a cast and trusts persisted localStorage data.
The `merge` validator only checks the descriptor shape, not state slots.

**Fix (measured):** Don't build a generic typed-store framework. Define a
`TabState` interface per descriptor kind (`NetworkTabState { view, component, row,
tables?: … }`) and make `tabPath`/`resolveTab`/`useActiveTabState` use them. The
runtime `str()` guards already exist and stay — this is about compile-time reads.

### 2.11 `LogViewer` has a dead `active` prop
**File:** `src/features/runs/RunDetailPage.tsx:46,334`

**Problem:** `active` is hardcoded `true` at the only call site; the prop suggests
streaming is conditional when it isn't. Terminal runs still open an SSE stream (backend
replays and closes — acceptable, but the prop pretends otherwise).

**Fix:** Drop the prop, or wire it to something real (`active={!terminal}` with a static
fetch for finished runs). Dropping it is the honest one-line fix.

---

## P3 — Performance

### 3.1 ECharts imported wholesale
**Files:** `src/features/analytics/EChart.tsx:2`, `ChartCard.tsx:3`

**Problem:** `import * as echarts from "echarts"` pulls the full library (all chart
types, all components — ~1 MB min) into the analytics chunk. The app uses bar, line,
grid, tooltip, legend, dataZoom, time axis only.

**Fix:** Use the tree-shakable API: `echarts/core` + `BarChart, LineChart` +
`GridComponent, TooltipComponent, LegendComponent, DataZoomComponent` + `CanvasRenderer`,
registered once in `EChart.tsx`. Typically cuts the echarts payload by ~60%. Type imports
switch to `echarts/core`'s `ComposeOption`.

### 3.2 Map geodata is fetched through the generic table endpoint
**File:** `src/features/map/geodata.ts:15-52`

**Problem:** Building the map means paginating *every* row of Bus/Line/Link/Transformer/
Generator/Load/StorageUnit/Store through the generic component endpoint, 500 rows per
request, all columns included — for a large network that's dozens of requests and far
more data than the map needs (it uses ~6 columns per component).

**Fix (backend + frontend):** Add a `GET /networks/{id}/geodata` endpoint that returns
exactly the needed columns (or ready GeoJSON) in one response. The frontend assembly in
`buildGeodata` then shrinks to a fetch + colorize. Until then the current worker-pool
approach is a reasonable stopgap (it's already marked `ponytail:`). Coordinate with
backend owners.

### 3.3 Quadratic column lookup in the tables view
**File:** `src/features/tables/TablesView.tsx:253`

**Problem:** `data.columns.indexOf(col)` runs per visible cell → O(rows × cols²) per
render. With 100 rows × 50 columns that's 250k comparisons per keystroke of the search
box (each render).

**Fix:** Precompute `const colIndex = useMemo(() => new Map(data.columns.map((c,i)=>[c,i])), [data])`
and use `colIndex.get(col)`.

### 3.4 Runs list polls app-wide every 5 s
**Files:** `src/lib/api/queries.ts:153-162`, mounted permanently via `ActivityBar` and
`StatusBar` (`useActiveRunCount`)

**Problem:** Whenever any run is non-terminal, the whole app polls the runs list every
5 s regardless of whether any runs UI is visible. Acceptable today; will not scale to
many users/tabs, and it's the kind of hidden global behavior that surprises later.

**Fix:** Short term: document it where it lives and keep one subscription (falls out of
item 2.1's `useRunList`). Longer term: a single SSE/WebSocket "run events" subscription
that patches the query cache — worth designing when runs become central. Don't build the
socket now; record the intent.

### 3.5 SSE flush timer runs even when idle
**File:** `src/lib/api/sse.ts:31,61`

**Problem:** `setLines([...buffer])` fires every 250 ms for the lifetime of the stream —
including after `done`/`error` and when no new lines arrived — re-rendering the log
viewer (up to 5000 lines) for nothing.

**Fix:** Track a `dirty` flag set in `push()`; the interval flushes only when dirty, and
gets cleared on `done`/`error`. Ten lines, removes constant idle re-renders.

---

## P4 — Hygiene, tooling, a11y

### 4.1 Remove dead dependencies
**File:** `package.json`

`next-themes`, `react-hook-form`, `@hookform/resolvers`, `zod`, `@tanstack/react-table`
have zero imports in `src/` (react-hook-form is referenced only by the unused
`components/ui/form.tsx`). Theming is hand-rolled in `stores/theme.ts`; forms are
controlled inputs; the table view is hand-rolled. Remove all five (and see 4.2). Keep
`puppeteer` (used by the headless verification workflow).

### 4.2 Delete unused shadcn primitives
**Files:** `src/components/ui/form.tsx`, `checkbox.tsx`, `popover.tsx`, `sheet.tsx`

No imports outside `components/ui/` itself. `toggle.tsx` **stays** (toggle-group imports
its variants). They can be re-added with `npx shadcn add` in seconds if ever needed.

### 4.3 No error boundary
**Files:** `src/App.tsx`, `src/components/shell/Workbench.tsx`

**Problem:** Any render-time error in any view unmounts the entire app to a white screen
(React default). With three heavyweight integrations (MapLibre, ECharts, Plotly) fed by
server data, a single malformed payload shouldn't kill the shell.

**Fix:** One small `ErrorBoundary` class component (~30 lines, message + "reload view"
button). Mount it around the editor `<Outlet/>` in Workbench (keeps shell + tabs alive)
and around the bottom/right panel bodies. No library needed.

### 4.4 Zero tests — start with the pure functions
**Problem:** There is no test runner at all, yet the riskiest logic is conveniently pure:
`resolveTab`/`tabPath` (round-trip property: `resolveTab(tabPath(e))` restores the
addressable state), `normalizeStat` (three payload shapes), `parseTupleLabel`,
`buildFilterQ`, `formatNumber`/`formatBytes`, `parseKeyValues`, `orderComponents`,
`hashColor` stability. Regressions here are silent (wrong charts, broken deep links).

**Fix:** Add `vitest` (works with the existing Vite config, no jsdom needed for these),
one `*.test.ts` next to each module above (~1–2 hours total), and run it in `build`
(`"build": "tsc -b && vitest run && vite build"`) or CI. Explicitly *not* asking for
component/E2E coverage yet.

### 4.5 Lint config is nearly empty; hooks-deps rule not enabled
**File:** `.oxlintrc.json`

**Problem:** Only `rules-of-hooks` and `only-export-components` are on. Stale-closure
bugs (the class the manual `eslint-disable-next-line react-hooks/exhaustive-deps` in
`Workbench.tsx:186` guards against) go unlinted. oxlint does ship
`react/exhaustive-deps` ([docs](https://oxc.rs/docs/guide/usage/linter/rules/react/exhaustive-deps)),
with some known false positives vs the ESLint original
([#20664](https://github.com/oxc-project/oxc/issues/20664),
[#17765](https://github.com/oxc-project/oxc/issues/17765)).

**Fix:** Enable `"react/exhaustive-deps": "warn"` plus the `correctness` category
default; keep it at warn until the false-positive noise is assessed. oxlint honors
`eslint-disable` comments, so the existing suppression keeps working.

### 4.6 `gen:api` requires a live backend
**File:** `package.json:11`

**Problem:** `openapi-typescript http://localhost:8000/...` means the committed
`schema.d.ts` silently drifts from the backend unless someone remembers to run both.

**Fix:** Have the backend CI (or a make target) export `openapi.json` to the repo, point
`gen:api` at the file, and add a CI check that regenerating produces no diff. This makes
API drift a build failure instead of a runtime surprise.

### 4.7 Keyboard accessibility of custom tab/list widgets
**Files:** `src/components/shell/TabStrip.tsx:80-99` (tab is a `div role="tab"` with
mouse handlers only), `src/features/runs/RunsPanel.tsx:148-155` (`role="button"
tabIndex={0}` but no key handler)

**Problem:** Editor tabs cannot be focused or activated by keyboard at all; runs rows are
focusable but Enter/Space do nothing. The rest of the app (real `<button>`s with
`aria-label`s) is notably good, which makes these two stand out.

**Fix:** TabStrip: give the tab `tabIndex={0}` and an `onKeyDown` (Enter/Space →
navigate, Delete/middle-click parity for close); full roving-tabindex arrow navigation is
optional polish. RunsPanel: add the Enter/Space handler or make the row a `<button>`.

### 4.8 Small one-liners (batch into any nearby PR)
- `src/features/auth/auth.tsx:51`: the context `value` object is rebuilt every render →
  wrap in `useMemo` so consumers don't re-render on unrelated AuthProvider renders.
- `src/lib/keys.ts:1`: `navigator.platform` is deprecated; switch to
  `navigator.userAgentData?.platform ?? navigator.platform`.
- `src/features/map/MapView.tsx:3-4`: mixes `import * as maplibregl` with named imports
  from the same module — pick one style.
- `src/lib/api/queries.ts:14-19`: `FilterAst`'s `or`/`not` variants are never produced by
  the frontend. Fine to keep (mirrors the backend AST) — add a comment saying so, or trim.
- `package.json:2`: package is named `app` — rename to `pypsa-app-frontend`.
- `src/index.css:63-64`: `--shadow-2xs` and `--shadow-xs` are identical; collapse or
  differentiate.

---

## Explicitly reviewed and fine (don't "fix")

- **Tab/URL architecture** (`stores/tabs.ts`, `Workbench.tsx` sync effect): the
  one-way `url → store` sync with `tabPath` as the inverse is the cleanest version of
  this pattern; the comments explain the invariants. Keep.
- **`components/ui/` shadcn primitives**: generated code, reviewed for usage only.
- **MapLibre worker workaround** (`MapView.tsx:9-12`): required by rolldown-vite ×
  maplibre v6; the comment documents why.
- **Log viewer without virtualization, runs panel without paging, geodata worker pool**:
  all carry `ponytail:` ceiling comments and are acceptable at current scale.
- **Mocked AssistantPanel behind `VITE_ASSISTANT`**: correctly hidden by default; decide
  its fate when a real endpoint exists (it self-labels as mocked, no action now).
- **`schema.d.ts` committed**: right call for build reproducibility; see 4.6 for drift.
