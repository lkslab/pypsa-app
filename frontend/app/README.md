# pypsa-app frontend

React + TypeScript SPA, built by Vite into `src/pypsa_app/backend/static/app`, from where the
API container serves it. `npm run dev` serves the app with hot reload during development;
`npm run build` is what ships.

```
npm run build   # tsc -b && vitest run && vite build
npm test        # vitest only
npm run lint    # oxlint
```

Regenerate `src/lib/api/schema.d.ts` in two steps: `uv run python scripts/dump_openapi.py` from
the repo root, then, from `frontend/app`:

```
npx --package typescript@5.9.3 --package openapi-typescript@7.13.0 openapi-typescript ../../openapi.json -o src/lib/api/schema.d.ts
```

## The shape of the app

Almost every screen is an ordinary routed page inside `components/shell/AppShell.tsx`: a nav
rail on the left, the routed page on the right. Networks, runs, projects, settings and admin
are all just pages, declared in one route table in `src/App.tsx`.

The exception is the workspace, the app's one tabbed surface, mounted under
`/projects/:projectId/*`. There the shell reads:

```
sidebar | editor | chat
```

The sidebar with the project tree belongs to `AppShell`. `features/workspace/WorkspaceFrame.tsx`
owns the editor and the chat as two resizable columns, and the chat column only exists where the
agent is enabled. One chat toggle lives top-right, at the rightmost tab strip's end while the
chat is closed and inside the chat panel's header once open. `stores/workspace-layout.ts`
remembers which columns are showing and how wide they sit, so a reload restores the frame the
user left.

**Tabs** are the artifacts worth editing side by side, and there are three kinds: `network`,
`report` and `run`. `src/stores/tabs.ts` is the source of truth; the URL is a projection of
the focused group's active tab, maintained by `components/shell/UrlSync.tsx`, which is the only
code that touches the router for tabs. Components never navigate to switch tabs, they call
store actions and the URL follows. `components/shell/editor-content.ts` maps each tab kind to
the lazy component that renders it. Content reads *its own* tab through `stores/tab-context.ts`,
never "the active tab", so the same component works in both editor groups.

`components/shell/EditorArea.tsx` lays out the editor groups, one full-size or two side by
side, and `EditorGroup.tsx` pairs a tab strip with its content.

Start at `src/stores/tabs.ts` and `src/features/workspace/WorkspaceFrame.tsx` — between them
they explain most of the shell.

## Directories

| Path | Holds |
|---|---|
| `src/components/ui/` | Base UI primitives (Base UI + Tailwind), no domain knowledge |
| `src/components/shell/` | App chrome: nav rail, editor area and groups, tab strip, URL sync, dialog host |
| `src/components/palette/` | The command palette and the commands it offers |
| `src/features/assistant/ai-elements/` | Chat rendering primitives — message, response, tool call |
| `src/components/` (root) | Widgets shared across features — list controls and rows, confirm dialog, error boundary |
| `src/features/<domain>/` | One domain each: its pages, its panels, its dialogs |
| `src/stores/` | Zustand stores and the hooks that read them. `tabs`, `workspace-layout` and `theme` persist to localStorage. `auth.ts` is the session and capability source of truth |
| `src/lib/` (root) | Leaf utilities — formatting, keys, small hooks. Imports nothing from the app |
| `src/lib/api/` | `client.ts` is the HTTP boundary, `queries/` the cached reads and writes (barrel `index.ts`, one file per domain, `keys.ts` cache-key factories, `shared.ts`) |
| `src/lib/registry/` | Static PyPSA knowledge: component specs, carrier colours |

Three stores persist, each under its own key: `tabs` as `pypsa-editor-tabs`,
`workspace-layout` as `pypsa-workspace-layout`, `theme` as `pypsa-theme`. The tab and layout
stores are versioned and validate what they load, since a stale blob is cheap to drop and
expensive to crash on.

`features/map` and `features/tables` are the two sections of a network tab, declared in
`features/networks/sections.tsx` and rendered by `components/shell/TabPage.tsx`, the section
stored on the tab as `section`.

The report is a Tiptap document: `features/reports/doc/` holds the editor extensions
(`chart-node.ts`, `row-node.ts`, `callout.ts`, `code-block.ts`, `entity-ref-node.ts`,
`unknown-directive.ts`, `extensions.ts`, `editor.ts`) and the markdown round trip.
`ChartNodeView.tsx` renders a chart directive as a live `ChartFrame`, `CodeCellNodeView.tsx` renders
a code cell, and `use-report-doc.ts` owns the debounced save and the 409 that means someone else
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
  `components/shell/AppDialogs.tsx`, so a feature never imports another feature's dialog.
