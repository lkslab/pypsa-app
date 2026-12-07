# pypsa-app frontend

React + TypeScript SPA, built by Vite into `src/pypsa_app/backend/static/app`, from where the
API container serves it. `npm run dev` serves the app with hot reload during development;
`npm run build` is what ships.

```
npm run build   # tsc -b && vitest run && vite build
npm test        # vitest only
npm run format  # oxfmt
npm run lint    # oxlint, incl. @shadcn/lint and design/banned-classes
```

Regenerate `src/lib/api/schema.d.ts` from the repo root with
`uv run --no-sync pre-commit run dump-openapi --all-files; uv run --no-sync pre-commit run generate-schema-types --all-files`, both enforced by pre-commit.

## The shape of the app

Almost every screen is an ordinary routed page inside `shell/AppShell.tsx`: a nav
rail on the left, the routed page on the right. Networks, runs, projects, settings and admin
are all just pages, declared in one route table in `src/App.tsx`.

The exception is the workspace, the app's one tabbed surface, mounted under
`/projects/:projectId/*`. There the shell reads:

```
sidebar | editor | chat
```

The sidebar with the project explorer belongs to the shell (`src/shell/`); `App.tsx` is the route table only. `workspace/WorkspaceFrame.tsx` owns the
editor and the chat as two resizable columns, and the chat column only exists where the agent is
enabled. The one chat toggle lives top-right in the shell header, whether the chat is open or
closed. `workspace/` remembers which
columns are showing and how wide they sit, so a reload restores the frame the user left.

`src/workspace/` is the engine of that surface; `src/shell/` is the chrome (`RootLayout`,
`AppShell`, sidebar and explorer, project switcher, command palette, dialog host, shell store). Each
pinnable kind declares an `explorer` entry on its `kind.ts`; the explorer, the palette's entity
commands, the pins and the link index iterate `KINDS`, and `explorer-model.ts` is pure over the
composed domain lists.

**Tabs** are the artifacts worth editing side by side, and there are three kinds: `network`,
`report` and `run`. Each kind is one `features/<kind>/kind.ts`, registered in the one table
`workspace/kinds.ts`. `workspace/store.ts` is the source of truth; the URL is a projection of the
focused group's active tab, maintained by `workspace/UrlSync.tsx`, which is the only code that
writes the router from the store. There are two doors: `tabHref` (`workspace/codec.ts`) for
anything a user may middle-click or copy, and `openTab` (`workspace/actions.ts`) for programmatic
opens. Content reads *its own* tab through `useTabEntry`/`useTabField` (`workspace/hooks.ts`),
never "the active tab", so the same component works in both editor groups.

`workspace/EditorArea.tsx` lays out the editor groups, one full-size or two side by side, and
`EditorGroup.tsx` pairs a `TabStrip` with the active tab's kind `content`, which renders a `TabPage`.

Start at `src/workspace/kinds.ts` and `src/workspace/WorkspaceFrame.tsx` — between them they
explain most of the shell.

## Directories

| Path | Holds |
|---|---|
| `src/components/ui/` | Base UI primitives (Base UI + Tailwind), no domain knowledge |
| `src/workspace/` | The one tabbed surface: kind table, tab store, URL codec and sync, editor area, groups, tab strip, tab page |
| `src/shell/` | App chrome: `RootLayout`, nav rail, sidebar and explorer, breadcrumb bar, project switcher, command palette, dialog host, shell store |
| `src/components/` (root) | Widgets shared across features — list controls and rows, confirm dialog, error boundary |
| `src/features/<domain>/` | One domain each: its pages, its panels, its dialogs |
| `src/stores/` | Zustand stores and the hooks that read them. `auth.ts` is the session and capability source of truth |
| `src/lib/` (root) | Leaf utilities — formatting, keys, small hooks. Imports nothing from the app |
| `src/lib/api/` | `client.ts` is the HTTP boundary, `queries/` the cached reads and writes (barrel `index.ts`, one file per domain, each `lib/api/queries/<domain>.ts` exports its own key factory, `shared.ts`) |
| `src/lib/registry/` | Static PyPSA knowledge: component specs, carrier colours |

Four stores persist, each under its own key: `workspace/store.ts` as `pypsa-workspace`,
`shell/store.ts` as `pypsa-sidebar`, the file chooser (`features/projects`) as `pypsa-file-chooser`,
`lib/theme.ts` as `pypsa-theme`. The orphaned `pypsa-workspace-layout` key is no longer read. There are no versions and no migrations: a stored blob is parsed and what does
not validate is dropped (`workspace/persistence.ts`). Alpha users lose their open tabs and layout
once; the old `pypsa-editor-tabs` key is no longer read.

`lib/storage.ts` is the one sanctioned direct-`localStorage` path (`readString`/`writeString`/
`readJson`/`writeJson`): raw `localStorage` throws in a private window or on a full quota, so these
helpers catch that and degrade to `null` / a no-op; zustand's `persist` is the other sanctioned path.
The raw keys of `lib/storage.ts` are `pypsa-dev-banner-dismissed`, `pypsa-version-cache` and `pypsa-cols-*` (one per
table, suffixed by the caller's own storage key).

`features/networks/map` and `features/networks/tables` are the two sections of a network tab, declared in
`features/networks/kind.ts`, rendered by `features/networks/sections.tsx` and `workspace/TabPage.tsx`,
the section stored on the tab as `section`. `features/networks/map/fields.ts` declares the map's URL fields.
`features/networks/map` reads four endpoints under `GET /projects/{id}/networks/map`: the bare path for
geometry, `map/snapshots` for the snapshot axis, `map/sources` for the catalog of statistics and
attributes the record can show, and `map/values` for one source's values per bus or branch, per step
when it varies in time.

`features/map/layers` is the layer-type registry under the project Map tab and the Open on map dialog.
`contract.ts` declares a `LayerType`: a zod `params` schema whose `parse({})` gives the defaults, `load` (the
query options), `build` (data, params and time to a scene, bounds, legend and hover), and optionally `pickMode`,
`timeAxis`, `Controls` and `Inspector`. A `LayerInstance` is `{id, type, source, params, visible, opacity}`.
`registry.ts` is the only file that lists the types; `resolveLayers` turns an ordered instance list and its
`useLayerStates` into one engine group per layer, merged bounds and `routeHover`. To add a type, write its
`LayerType` in a new file here and add it to the `createRegistry` list in `registry.ts`.

The report is a Tiptap document: `features/reports/doc/` holds the editor extensions
(`chart-node.ts`, `row-node.ts`, `callout.ts`, `code-block.ts`, `entity-ref-node.ts`,
`opaque-block.ts`, `highlight.ts`, `extensions.ts`, `editor.ts`) and the markdown round trip.
`ChartNodeView.tsx` renders a chart directive as a live `ChartFrame`, and `use-report-doc.ts` owns the debounced save and the 409 that means someone else
saved first.

## Conventions

- Every backend call that wants caching goes through `lib/api/queries/`; its barrel's header names
  the few deliberate exceptions.
- `lib/` root and `lib/registry/` are leaves: they import nothing from `stores/` or `features/`.
  `lib/api/` is the one exception and it is deliberate — it is an orchestration layer, so a delete
  can close the tab that pointed at the deleted thing and a background task can report progress.
- `lib/api/schema.d.ts` is generated from the backend's OpenAPI document. Never edit it, and
  prefer its types over hand-written duplicates.
- Errors from writes surface through `showApiError`; failed reads render inline via
  `ErrorState`, so a dead backend never reads as "nothing here yet".
- Cross-feature dialogs are requested through `stores/dialogs.ts` and hosted once in
  `shell/AppDialogs.tsx`, so a feature never imports another feature's dialog.
- Imports go downward only, checked by `src/test/structure/layers.test.ts`: `lib`/`hooks` < `components`
  root, `ui`, `chart` < `components/map` and `stores` < `workspace` < `components/references` < `features` < `shell` <
  `App`/`main`. Deep feature paths (`@/features/<domain>/...`) appear in four files only: `App.tsx`,
  `shell/AppDialogs.tsx`, `workspace/kinds.ts` and `features/networks/sections.tsx`. `workspace/kinds.ts` is the one upward
  edge, to `features/<kind>/kind.ts`.
- Run state is worded and coloured in one place: `components/run-status` with `lib/run-status`.
- Fast Refresh: component files export only components; constants, hooks and helpers live in sibling
  `.ts` files (`ui/*-variants.ts`, `reports/use-report-doc.ts`, `workspace/section-context.ts`).
