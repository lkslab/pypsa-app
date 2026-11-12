/**
 * Shared setup of the RunPage test files: a run mounted inside a live tab over a
 * strict stub that routes everything the page reads, config snapshots included.
 */
import { screen } from "@testing-library/react"
import { afterEach, beforeAll, beforeEach, vi } from "vitest"
import { QueryBoundary } from "@/components/QueryBoundary"
import { useDialogStore } from "@/stores/dialogs"
import { useActiveSessions } from "@/features/assistant"
import { OwnerGuard, TabProvider } from "@/workspace"
import { activeEntry, DEFAULT_FRAME, groupsOf, useTabStore } from "@/workspace"
import {
  LIST_META,
  ME,
  RUN,
  renderApp,
  routeAuth,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import type { ConfigDeviationsResponse } from "@/lib/api/types"
import type { components } from "@/lib/api/schema"
import RunPage from "./RunPage"

// ScrollArea (Outputs, Overview) asks the viewport for its animations, which jsdom lacks.
Element.prototype.getAnimations ??= () => []

export const RUN_ID = "11111111-1111-1111-1111-111111111111"
export const PROJECT_ID = "p1"

export const run = (overrides: Partial<typeof RUN> = {}) => ({
  ...RUN,
  id: RUN_ID,
  project_id: PROJECT_ID,
  workflow: "pypsa-eur",
  status: "RUNNING" as const,
  started_at: "2026-01-01T00:00:00Z",
  git_sha: "abcdef1234",
  backend: { id: "b1", name: "cluster", is_active: true },
  jobs_finished: 1,
  total_job_count: 4,
  ...overrides,
})

// For the role line, which names the project the role comes from.
export const PROJECT = {
  id: PROJECT_ID,
  name: "Nordics",
  description: null,
  effective_role: "editor" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
} satisfies components["schemas"]["ProjectResponse"]

export let http: FetchStub

/** Registers the per-test reset every RunPage file shares. */
export function installRunPageLifecycle() {
  // The section bodies load lazily mid-render; warming the chunk keeps the first test inside findBy's window.
  beforeAll(() => import("./sections"), 30_000)

  beforeEach(() => {
    http = stubFetch()
    ScriptedEventSource.reset()
    vi.stubGlobal("EventSource", ScriptedEventSource)
    useDialogStore.setState({ open: null })
    useActiveSessions.setState({ activeSessions: {} })
    useTabStore.setState({ frame: { ...DEFAULT_FRAME, chat: false } })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })
}

// The frame's section bar renders once the run has loaded, whatever section
// is active, so it is a section-independent "the page is up" signal, unlike
// "pypsa-eur", which only shows on Overview.
export const loaded = () => screen.findByRole("tab", { name: /overview/i })
/** The run tab's own state, where section and job live. */
export const tabState = () => groupsOf(useTabStore.getState())[0]?.entries[0]?.state.fields ?? {}
export const scratchState = () =>
  groupsOf(useTabStore.getState())[0]?.entries[0]?.state.scratch ?? {}
export const runTabOpen = () =>
  groupsOf(useTabStore.getState()).some((g) => g.entries.some((e) => e.key === `run:${RUN_ID}`))

/** The run tab as the editor group mounts it, following the live store. */
function Host() {
  const group = useTabStore((s) => groupsOf(s)[0])
  const entry = group && activeEntry(group)
  if (!entry) return null
  return (
    <TabProvider groupId={group.id} entry={entry} isFocused>
      <QueryBoundary
        notFound={null}
        onNotFound={() => useTabStore.getState().close(group.id, entry.key)}
      >
        <OwnerGuard groupId={group.id} entry={entry}>
          <QueryBoundary>
            <RunPage />
          </QueryBoundary>
        </OwnerGuard>
      </QueryBoundary>
    </TabProvider>
  )
}

/** What a snapshot route answers: the file's text, or an error status. */
type Snapshot = string | { status: number; detail: string }

export function routeConfig(id: string, snapshot: Snapshot) {
  // A literal-free path opts out of the schema check, which only knows JSON bodies.
  if (typeof snapshot === "string") http.route(`/api/v1/runs/${id}/config`, snapshot, 200)
  else http.route(`/api/v1/runs/${id}/config`, { detail: snapshot.detail }, snapshot.status)
}

export function routeDeviations(
  id: string,
  deviations: ConfigDeviationsResponse | { status: number; detail: string },
) {
  if ("status" in deviations)
    http.route(
      `/api/v1/runs/${id}/config/deviations`,
      { detail: deviations.detail },
      deviations.status,
    )
  else http.route(`/api/v1/runs/${id}/config/deviations`, deviations, 200)
}

/**
 * Signs in as `username`, with the deployment's runs flag as given. The config
 * tab's reads default to what a run predating snapshots answers: 404 for both.
 */
export const setup = ({
  username = "alice",
  runsEnabled = true,
  runOverrides = {} as Partial<typeof RUN>,
  runMissing = false,
  runFails = false,
  runsList = [] as Partial<typeof RUN>[],
  mode = "server" as "server" | "local",
  /** Holds the `/auth/me` read open, so the auth mode stays "loading". */
  authPending = false,
  state = {} as Record<string, unknown>,
  activeProjectId = PROJECT_ID,
  config = { status: 404, detail: "No config snapshot" } as Snapshot,
  deviations = { status: 404, detail: "none" } as
    | ConfigDeviationsResponse
    | { status: number; detail: string },
  /** Snapshots of the runs a compare picks, by run id. */
  otherConfigs = {} as Record<string, string>,
  /** The tab entry's scratch state, as a persisted compare choice would leave it. */
  scratch = {} as Record<string, unknown>,
} = {}) => {
  routeAuth(http, { version: { mode, runs_enabled: runsEnabled }, me: { ...ME, username } })
  if (authPending) http.route("/api/v1/auth/me", () => new Promise(() => {}))
  if (runFails) {
    http.route(`/api/v1/runs/${RUN_ID}`, { detail: "Database unavailable" }, 500)
  } else if (runMissing) {
    http.route(`/api/v1/runs/${RUN_ID}`, { detail: "Run not found" }, 404)
  } else {
    http.route(`/api/v1/runs/${RUN_ID}`, run(runOverrides))
  }
  // Overview's tiles and the failure banner read the job records; a test that cares routes its own.
  http.route(`/api/v1/runs/${RUN_ID}/jobs`, { jobs: [], rules: [], rulegraph: null })
  routeConfig(RUN_ID, config)
  routeDeviations(RUN_ID, deviations)
  for (const [id, text] of Object.entries(otherConfigs)) routeConfig(id, text)
  http.route("/api/v1/runs/", { data: runsList.map((r) => ({ ...RUN, ...r })), meta: LIST_META })
  // A literal path keeps the route schema-checked against RUN.project_id, a template string would widen it to `string`.
  http.route(`/api/v1/projects/${PROJECT_ID}/workdir`, { path: "", entries: [], stale: false })
  // Overview's meta line names the project the role comes from.
  routeProject(http, PROJECT)

  const key = `run:${RUN_ID}`
  useTabStore.setState({
    projects: {
      [activeProjectId]: {
        groups: [
          {
            id: "g1",
            entries: [
              {
                key,
                desc: { kind: "run", runId: RUN_ID, projectId: activeProjectId },
                state: { fields: state, scratch },
              },
            ],
            activeKey: key,
          },
        ],
        focusedGroupId: "g1",
      },
    },
    activeProjectId,
  })
  return renderApp(<Host />, { route: `/projects/${activeProjectId}/runs/${RUN_ID}`, stub: http })
    .client
}
