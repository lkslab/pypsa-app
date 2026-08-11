# pypsa-app frontend

React + TypeScript SPA, built by Vite into `src/pypsa_app/backend/static/app`, from where the
API container serves it. There is no dev server in the normal loop: `npm run build` is what
goes live.

```
npm run build   # tsc -b && vitest run && vite build
npm test        # vitest only
npm run lint    # oxlint
npm run gen:api # regenerate src/lib/api/schema.d.ts from a running backend
```

## The shape of the app

The window is a workbench, borrowed from VS Code's model: an activity bar, three docks that
hold **tools**, and an editor area that holds **tabs**. Two subsystems, each declared in one
place.

**Tabs** are opened artifacts — a network, a run, the admin page. `src/stores/tabs.ts` is the
source of truth; the URL is a projection of the focused group's active tab, maintained by
`components/shell/UrlSync.tsx`, which is the only code that touches the router for tabs.
Components never navigate to switch tabs, they call store actions and the URL follows.
`components/shell/editor-content.ts` maps each tab kind to the lazy component that renders it.
Content reads *its own* tab through `stores/tab-context.tsx`, never "the active tab", so the
same component works in both editor groups.

**Tools** are the dockable panels — outline, networks, runs, tasks, inspector, assistant.
`src/tools/registry.tsx` declares every one of them and `src/tools/types.ts` defines the
contract: a tool takes no props, so any dock can render it without knowing what it needs.
`stores/docks.ts` owns which dock holds which tool and which one is showing.

Start at `src/tools/types.ts` and `src/stores/tabs.ts` — between them they explain most of the
shell.

## Directories

| Path | Holds |
|---|---|
| `src/components/ui/` | Base UI primitives (Base UI + Tailwind), no domain knowledge |
| `src/components/shell/` | The workbench chrome: activity bar, docks, tab strip, URL sync |
| `src/components/` (root) | Widgets shared across features — list controls, confirm dialog, error boundary |
| `src/features/<domain>/` | One domain each: its pages, its dock tool, its dialogs |
| `src/stores/` | Zustand stores and the hooks that read them. `tabs`, `docks`, `theme` and `tool-chrome` persist to localStorage. `auth.tsx` is the session and capability source of truth |
| `src/lib/` (root) | Leaf utilities — formatting, keys, small hooks. Imports nothing from the app |
| `src/lib/api/` | `client.ts` is the HTTP boundary, `queries.ts` the cached reads and writes |
| `src/lib/registry/` | Static PyPSA knowledge: component specs, carrier colours |
| `src/tools/` | The dockable-tool registry and its contract |

`features/map`, `features/tables` and `features/reports` are the three views of
`features/workspace`, the network editor tab.

The report is a document, not a dashboard: `features/reports/blocks.ts` mirrors the backend's
block union, `Block.tsx` renders one block on any surface (the document today, a map overlay
later), `stat-batcher.ts` collapses every block's statistics request in a tick into one
`/statistics/batch` task, and `use-report.ts` owns the debounced save and the 409 that means
someone else saved first.

## Conventions

- Every backend call that wants caching goes through `lib/api/queries.ts`; its header names the
  few deliberate exceptions.
- `lib/` root and `lib/registry/` are leaves: they import nothing from `stores/` or `features/`.
  `lib/api/` is the one exception and it is deliberate — it is an orchestration layer, so a delete
  can close the tab that pointed at the deleted thing and a background task can report progress.
- `lib/api/schema.d.ts` is generated from the backend's OpenAPI document. Never edit it, and
  prefer its types over hand-written duplicates.
- Errors from writes surface through `showApiError`; failed reads render inline via
  `ErrorState`, so a dead backend never reads as "nothing here yet".
- Cross-feature dialogs are requested through `stores/dialogs.ts` and hosted once in the
  workbench, so a feature never imports another feature's dialog.
