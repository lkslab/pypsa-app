/**
 * RunPage decides what a viewer is allowed to do with someone else's run, and
 * the server will refuse anything it gets wrong. The branches that matter
 * (runs switched off, a run you do not own, a run that has already finished)
 * are invisible to tsc, so they are rendered here. RunPage reads its run id and
 * section off its tab, so the harness mounts it inside a live tab.
 */
import { useState } from "react"
import { act, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter, useLocation } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { useDialogStore } from "@/stores/dialogs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { TabProvider } from "@/stores/tab-providers"
import { activeEntry, groupsOf, useTabStore } from "@/stores/tabs"
import {
  LIST_META,
  ME,
  RUN,
  RUN_JOBS,
  VERSION,
  stubFetch,
  testQueryClient,
  type FetchStub,
} from "@/test/query-harness"
import { useRunConfig, useRunConfigDeviations } from "@/lib/api/queries"
import { ApiError } from "@/lib/api/client"
import type { ConfigDeviationsResponse } from "@/lib/api/client"
import type { components } from "@/lib/api/schema"
import { DeleteRunConfirm } from "./confirms"
import RunPage from "./RunPage"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
// ScrollArea (Outputs, Overview) asks the viewport for its animations, which jsdom lacks.
Element.prototype.getAnimations ??= () => []
// The logs tab opens an EventSource, which jsdom does not implement.
vi.stubGlobal(
  "EventSource",
  class {
    close() {}
    addEventListener() {}
    removeEventListener() {}
  },
)

// @pierre/diffs highlights via Shiki and virtualizes, neither of which jsdom can
// run, so stand-ins echo the props the config tab wires up.
vi.mock("@pierre/diffs/react", () => ({
  File: ({ file }: { file: { name: string; contents: string } }) => (
    <div data-testid="config-file" data-name={file.name}>
      {file.contents}
    </div>
  ),
  FileDiff: ({ fileDiff }: { fileDiff: { name?: string; prevName?: string } }) => (
    <div data-testid="config-diff">
      <span data-testid="diff-old">{fileDiff.prevName}</span>
      <span data-testid="diff-new">{fileDiff.name}</span>
    </div>
  ),
}))

// The snapshot fetch is the page's seam, so drive it here rather than through the
// JSON fetch stub, which cannot return text/plain cleanly.
vi.mock("@/lib/api/queries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/queries")>()),
  useRunConfig: vi.fn(),
  useRunConfigDeviations: vi.fn(),
}))

const cfg = (r: { data?: string; isLoading?: boolean; error?: unknown }) =>
  ({ data: r.data, isLoading: r.isLoading ?? false, error: r.error ?? null }) as unknown as ReturnType<
    typeof useRunConfig
  >

const dev = (r: { data?: ConfigDeviationsResponse; isLoading?: boolean; error?: unknown }) =>
  ({ data: r.data, isLoading: r.isLoading ?? false, error: r.error ?? null }) as unknown as ReturnType<
    typeof useRunConfigDeviations
  >

// The deviations lens is the config tab's default, so unless a test wires it up
// it answers 404 and the tab degrades to the raw view it used to always show.
const noDeviations = () =>
  vi.mocked(useRunConfigDeviations).mockReturnValue(dev({ error: new ApiError(404, "none") }))

const RUN_ID = "11111111-1111-1111-1111-111111111111"
const PROJECT_ID = "p1"

const run = (overrides: Partial<typeof RUN> = {}) => ({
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
const PROJECT = {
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

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useDialogStore.setState({ open: null })
  useWorkspaceLayout.setState({ activeSessions: {}, chat: false })
  noDeviations()
})

/** Exposes the current route so a test can assert on a redirect. */
function LocationProbe() {
  const location = useLocation()
  return <div data-testid="pathname">{location.pathname}</div>
}

const pathname = () => screen.getByTestId("pathname").textContent
// The frame's section bar renders once the run has loaded, whatever section
// is active, so it is a section-independent "the page is up" signal, unlike
// "pypsa-eur", which only shows on Overview.
const loaded = () => screen.findByRole("tab", { name: /overview/i })
/** The run tab's own state, where section and job live. */
const tabState = () => groupsOf(useTabStore.getState())[0]?.entries[0]?.state ?? {}
const runTabOpen = () => groupsOf(useTabStore.getState()).some((g) => g.entries.some((e) => e.key === `run:${RUN_ID}`))

/** The run tab as the editor group mounts it, following the live store. */
function Host() {
  const group = useTabStore((s) => groupsOf(s)[0])
  const entry = group && activeEntry(group)
  if (!entry) return null
  return (
    <TabProvider groupId={group.id} entry={entry} isFocused>
      <RunPage />
    </TabProvider>
  )
}

function renderPage(state: Record<string, unknown> = {}, activeProjectId = PROJECT_ID) {
  const key = `run:${RUN_ID}`
  useTabStore.setState({
    projects: {
      [activeProjectId]: {
        groups: [{ id: "g1", entries: [{ key, desc: { kind: "run", runId: RUN_ID }, state }], activeKey: key }],
        focusedGroupId: "g1",
      },
    },
    activeProjectId,
  })
  const client = testQueryClient()
  render(
    <MemoryRouter initialEntries={[`/projects/${activeProjectId}/runs/${RUN_ID}`]}>
      <QueryClientProvider client={client}>
        <AuthProvider>
          <Host />
          <LocationProbe />
        </AuthProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
  return client
}

/** Signs in as `username`, with the deployment's runs flag as given. */
const setup = ({
  username = "alice",
  runsEnabled = true,
  permissions = [] as string[],
  runOverrides = {} as Partial<typeof RUN>,
  runMissing = false,
  runsList = [] as Partial<typeof RUN>[],
  mode = "server" as "server" | "local",
  state = {} as Record<string, unknown>,
  activeProjectId = PROJECT_ID,
} = {}) => {
  http.route("/api/v1/version/", { ...VERSION, mode, runs_enabled: runsEnabled })
  http.route("/api/v1/auth/me", { ...ME, username, permissions })
  if (runMissing) {
    http.route(`/api/v1/runs/${RUN_ID}`, { detail: "Run not found" }, 404)
  } else {
    http.route(`/api/v1/runs/${RUN_ID}`, run(runOverrides))
  }
  http.route("/api/v1/runs/", { data: runsList.map((r) => ({ ...RUN, ...r })), meta: LIST_META })
  // A literal path keeps the route schema-checked against RUN.project_id, a template string would widen it to `string`.
  http.route(`/api/v1/projects/${PROJECT_ID}/workdir`, { path: "", entries: [] })
  http.route(`/api/v1/projects/${PROJECT_ID}/networks`, { data: [] })
  // Overview's meta line names the project the role comes from.
  http.route(`/api/v1/projects/${PROJECT_ID}`, PROJECT)
  // Logs is the timeline, so a live run, landing there, fetches its jobs on mount.
  http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)

  return renderPage(state, activeProjectId)
}

describe("RunPage", () => {
  it("says so when the server has runs switched off", async () => {
    setup({ runsEnabled: false })
    expect(await screen.findByText(/runs are not enabled/i)).toBeInTheDocument()
    // And asks for nothing about the run it will not show.
    expect(http.requests.some((r) => r.path.includes(RUN_ID))).toBe(false)
  })

  it("shows the run once it loads", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(screen.getByText(/cluster/)).toBeInTheDocument()
  })

  it("shows the Overview metadata line with sha, backend, configfile and the project role", async () => {
    setup({ runOverrides: { status: "COMPLETED", configfile: "config/test/config.validator.yaml" } })
    await loaded()
    expect(screen.getByText("abcdef12")).toBeInTheDocument()
    expect(screen.getByText("cluster")).toBeInTheDocument()
    expect(screen.getByText("config/test/config.validator.yaml")).toBeInTheDocument()
    // The project fetch behind the role line resolves after the run itself.
    expect(await screen.findByText("Editor via Nordics")).toBeInTheDocument()
  })

  it("labels the Jobs tile with done/total and the percent as its context line", async () => {
    setup({ runOverrides: { status: "COMPLETED", jobs_finished: 1, total_job_count: 4 } })
    // No failed rule, which would take the context line's place.
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, { jobs: [], rules: [], rulegraph: null })
    await loaded()
    expect(await screen.findByText("1/4")).toBeInTheDocument()
    expect(screen.getByText("25%")).toBeInTheDocument()
  })

  it("shows exit 1 on Overview for a nonzero exit code", async () => {
    setup({ runOverrides: { status: "COMPLETED", exit_code: 1 } })
    await loaded()
    expect(screen.getByText("exit 1")).toBeInTheDocument()
  })

  it("shows the no-telemetry badge on Overview when telemetry_missing is true", async () => {
    setup({ runOverrides: { status: "COMPLETED", telemetry_missing: true } })
    await loaded()
    expect(screen.getByText("no telemetry")).toBeInTheDocument()
  })

  it.each([false, null])("hides the no-telemetry badge when telemetry_missing is %s", async (value) => {
    setup({ runOverrides: { status: "COMPLETED", telemetry_missing: value } })
    await loaded()
    expect(screen.queryByText("no telemetry")).not.toBeInTheDocument()
  })

  it("shows no exit code badge for a zero or missing exit code", async () => {
    setup({ runOverrides: { status: "COMPLETED", exit_code: 0 } })
    await loaded()
    expect(screen.queryByText(/^exit /)).not.toBeInTheDocument()
  })

  it("lists skipped paths on the overview when a collect skipped some", async () => {
    setup({
      runOverrides: {
        status: "COMPLETED",
        skipped_paths: ["results/base.nc", "logs/solve.log"],
      },
    })
    await loaded()
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.getByText("Kept the project's newer copy")).toBeInTheDocument()
    expect(screen.getByText("results/base.nc")).toBeInTheDocument()
    expect(screen.getByText("logs/solve.log")).toBeInTheDocument()
  })

  it("hides the skipped-paths block when nothing was skipped", async () => {
    setup({ runOverrides: { status: "COMPLETED", skipped_paths: [] } })
    await loaded()
    expect(screen.queryByText("Kept the project's newer copy")).not.toBeInTheDocument()
  })

  it("shows the Jobs, Peak memory and CPU time tiles from RUN_JOBS", async () => {
    setup({
      runOverrides: {
        status: "FAILED",
        jobs_finished: 2,
        total_job_count: 3,
        failed_job: {
          snakemake_job_id: 3,
          rule: "write_output",
          error_message: "fixture workflow: failing on purpose",
          traceback: "Traceback (most recent call last):\n  ...\nRuntimeError: failing on purpose",
          log_path: "logs/write_output.log",
        },
      },
    })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()

    expect(await screen.findByText("2/3")).toBeInTheDocument()
    expect(screen.getByText("1 failed")).toBeInTheDocument()
    expect(screen.getByText("42.0 MB")).toBeInTheDocument()
    expect(screen.getByText("per_sample")).toBeInTheDocument()
  })

  it("shows the failure block's rule, job context and folded traceback from RUN_JOBS", async () => {
    setup({
      runOverrides: {
        status: "FAILED",
        total_job_count: 3,
        failed_job: {
          snakemake_job_id: 3,
          rule: "write_output",
          error_message: "fixture workflow: failing on purpose",
          traceback: "Traceback (most recent call last):\n  ...\nRuntimeError: failing on purpose",
          log_path: "logs/write_output.log",
        },
      },
    })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()

    expect(await screen.findByText("write_output")).toBeInTheDocument()
    expect(screen.getByText(/job 3 of 3/)).toBeInTheDocument()
    const trigger = screen.getByRole("button", { name: /show traceback \(3 lines\)/i })
    expect(screen.queryByText(/Traceback \(most recent call last\)/)).not.toBeInTheDocument()
    const { default: userEvent } = await import("@testing-library/user-event")
    await userEvent.click(trigger)
    expect(await screen.findByText(/Traceback \(most recent call last\)/)).toBeInTheDocument()
  })

  it("shows – and no benchmarks for a run without benchmark data", async () => {
    setup({
      runOverrides: {
        status: "FAILED",
        failed_job: {
          snakemake_job_id: 3,
          rule: "write_output",
          error_message: "boom",
        },
      },
    })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, {
      ...RUN_JOBS,
      rules: RUN_JOBS.rules.map((r) => ({ ...r, peak_rss_mb: null })),
    })
    await loaded()

    expect(await screen.findByText("no benchmarks")).toBeInTheDocument()
    expect(screen.getAllByText("–").length).toBeGreaterThan(0)
  })

  it("selects the Jobs tab and opens the job's drawer on Show job", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({
      runOverrides: {
        status: "FAILED",
        failed_job: {
          snakemake_job_id: 3,
          rule: "write_output",
          error_message: "boom",
        },
      },
    })
    // The Jobs tab fetches this on mount, so job 3 must be in the payload, or
    // the page's own handling for a missing job clears the field being asserted on.
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()
    await userEvent.click(await screen.findByRole("button", { name: /show job/i }))

    // The drawer is a modal, so Base UI marks the rest of the page inert.
    // Assert on the tab's own state, not the now-hidden tablist.
    expect(await screen.findByRole("heading", { name: "write_output" })).toBeInTheDocument()
    expect(tabState()).toMatchObject({ section: "jobs", job: "3" })
  })

  it("lands on Logs from the failure banner's Open logs", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "FAILED", error: "workflow could not be parsed" } })
    await loaded()
    await userEvent.click(await screen.findByRole("button", { name: /view logs/i }))

    expect(screen.getByRole("tab", { name: /logs/i })).toHaveAttribute("aria-selected", "true")
    expect(tabState()).toMatchObject({ section: "logs" })
  })

  it("opens the failed job's own log from the failure banner", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({
      runOverrides: {
        status: "FAILED",
        failed_job: { snakemake_job_id: 3, rule: "write_output", error_message: "boom" },
      },
    })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()
    await userEvent.click(await screen.findByRole("button", { name: /view logs/i }))

    expect(tabState()).toMatchObject({ section: "logs", "section:logs": { picked: 3, log: { job: 3 } } })
    expect(await screen.findByRole("region", { name: "Log" })).toHaveTextContent("write_output")
  })

  it("reopens the dispatching chat on the session that owns it, without navigating away", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED", agent_session_id: "sess-1" } })

    await userEvent.click(await screen.findByRole("button", { name: /dispatched from chat/i }))

    expect(useWorkspaceLayout.getState().activeSessions[PROJECT_ID]).toBe("sess-1")
    expect(useWorkspaceLayout.getState().chat).toBe(true)
    // Still on the run's own tab, nothing to navigate away to.
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
  })

  it("shows no chat link on Overview for a run without a session", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await loaded()
    expect(screen.queryByRole("button", { name: /dispatched from chat/i })).not.toBeInTheDocument()
  })

  it.each([
    ["owner", "RUNNING"],
    ["owner", "COMPLETED"],
    ["editor", "RUNNING"],
    ["editor", "COMPLETED"],
    ["viewer", "RUNNING"],
    ["viewer", "COMPLETED"],
  ] as const)(
    "offers no Cancel or More actions button, whatever the role or the run's status (%s, %s)",
    async (effective_role, status) => {
      const { default: userEvent } = await import("@testing-library/user-event")
      setup({ runOverrides: { effective_role, status } })
      await screen.findByRole("tab", { name: /overview/i })
      expect(screen.queryByRole("button", { name: /cancel/i })).not.toBeInTheDocument()
      expect(screen.queryByRole("button", { name: /more actions/i })).not.toBeInTheDocument()

      await userEvent.click(screen.getByRole("tab", { name: /overview/i }))
      expect(screen.queryByRole("button", { name: /cancel/i })).not.toBeInTheDocument()
      expect(screen.queryByRole("button", { name: /more actions/i })).not.toBeInTheDocument()
    },
  )

  it("shows no status badge or role line outside Overview", async () => {
    setup() // a live run, defaulting to Logs
    await loaded()
    expect(screen.getByRole("tab", { name: /logs/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByText("Running")).not.toBeInTheDocument()
    expect(screen.queryByText(/^Editor via /)).not.toBeInTheDocument()
  })

  it("offers Close tab for a run that is gone, instead of spinning", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runMissing: true })
    expect(await screen.findByText(/could not load/i)).toBeInTheDocument()
    expect(screen.getByText(/run not found/i)).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /try again/i })).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /close tab/i }))
    expect(runTabOpen()).toBe(false)
  })

  it("closes its tab after deleting the run being viewed", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    const client = setup({ runOverrides: { status: "COMPLETED" } })
    await loaded()

    // The confirm shares the page's query client, as in the real app.
    function ConfirmHarness() {
      const [open, setOpen] = useState(true)
      if (!open) return null
      return (
        <DeleteRunConfirm
          request={{ kind: "deleteRun", id: RUN_ID, label: "pypsa-eur" }}
          onOpenChange={setOpen}
        />
      )
    }
    render(
      <QueryClientProvider client={client}>
        <ConfirmHarness />
      </QueryClientProvider>,
    )

    http.reply({ message: "deleted" }, 200) // consumed by the DELETE call
    // Consumed by the refetch the delete's cache reset triggers, the run is truly gone now.
    http.route(`/api/v1/runs/${RUN_ID}`, { detail: "Run not found" }, 404)

    await userEvent.click(screen.getByRole("button", { name: "Delete run" }))

    await waitFor(() => expect(runTabOpen()).toBe(false))
    expect(screen.queryByText("pypsa-eur")).not.toBeInTheDocument()
  })

  it("renders no Output files card on the overview and never asks for an outputs list", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await loaded()
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByText("Output files")).not.toBeInTheDocument()
    expect(http.requests.some((r) => r.path === `/api/v1/runs/${RUN_ID}/outputs`)).toBe(false)
  })

  it("redirects to the run's own project when the route names a different one", async () => {
    setup({ activeProjectId: "other-project", state: { section: "config" } })
    await waitFor(() => expect(pathname()).toBe(`/projects/${PROJECT_ID}/runs/${RUN_ID}`))
  })

  it("asks for compare candidates from this project only", async () => {
    vi.mocked(useRunConfig).mockReturnValue(cfg({ data: "run:\n  co2limit: 0" }))
    setup({ runOverrides: { status: "COMPLETED" }, state: { section: "config" } })
    await loaded()
    await waitFor(() => {
      const list = http.requests.find((r) => r.path === "/api/v1/runs/")
      const filter = list && new URL(list.url).searchParams.get("filter_q")
      expect(filter).toContain('"project"')
      expect(filter).toContain(PROJECT_ID)
    })
  })
})

describe("RunPage sections", () => {
  it("shows the workflow name on Overview", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
  })

  it("shows a Bundle badge for a bundle run", async () => {
    setup({ runOverrides: { status: "COMPLETED", kind: "bundle" } })
    await loaded()
    expect(screen.getByText("Bundle")).toBeInTheDocument()
  })

  it("shows no Bundle badge for a study run", async () => {
    setup({ runOverrides: { status: "COMPLETED", kind: "study" } })
    await loaded()
    expect(screen.queryByText("Bundle")).not.toBeInTheDocument()
  })

  it("renders the section tabs, Inputs and Results after Overview, in order", async () => {
    setup()
    await loaded()
    const tabs = screen.getAllByRole("tab").map((t) => t.textContent)
    expect(tabs).toEqual(["Overview", "Inputs", "Results", "Jobs", "Logs", "Outputs", "Config"])
    expect(screen.queryByRole("tab", { name: /workflow/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("tab", { name: /compare/i })).not.toBeInTheDocument()
  })

  it("shows the run's comparisons on Results, asked for by its compare scope", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/board`, [])
    http.route(`/api/v1/projects/${PROJECT_ID}/ledger`, [])
    setup({ state: { section: "results" } })
    expect(await screen.findByText("Nothing to compare")).toBeInTheDocument()
    const request = http.requests.find((r) => r.path === `/api/v1/projects/${PROJECT_ID}/board`)
    const url = new URL(request!.url)
    expect(url.searchParams.get("kind")).toBe("compare")
    expect(url.searchParams.get("id")).toBe(RUN_ID)
  })

  it("shows the run's Inputs board, asked for by the run's scope", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/board`, [])
    http.route(`/api/v1/projects/${PROJECT_ID}/ledger`, [])
    setup({ state: { section: "inputs" } })
    expect(await screen.findByText("No inputs to show")).toBeInTheDocument()
    const request = http.requests.find((r) => r.path === `/api/v1/projects/${PROJECT_ID}/board`)
    const url = new URL(request!.url)
    expect(url.searchParams.get("kind")).toBe("run")
    expect(url.searchParams.get("id")).toBe(RUN_ID)
  })

  it("lands a live run on Logs", async () => {
    setup()
    await loaded()
    expect(screen.getByRole("tab", { name: /logs/i })).toHaveAttribute("aria-selected", "true")
  })

  it("lands a finished run on Overview", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await loaded()
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
  })

  it("honours a stored config section regardless of status", async () => {
    vi.mocked(useRunConfig).mockImplementation(((id?: string) =>
      id === RUN_ID ? cfg({ data: "run:\n  co2limit: 0" }) : cfg({})) as typeof useRunConfig)
    setup({ state: { section: "config" } })
    await loaded()
    expect(screen.getByRole("tab", { name: /config/i })).toHaveAttribute("aria-selected", "true")
    expect(await screen.findByTestId("config-file")).toBeInTheDocument()
  })

  it("falls back to the default section for a stale section the retired Workflow tab left behind", async () => {
    setup({ runOverrides: { status: "COMPLETED" }, state: { section: "workflow" } })
    await loaded()
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByRole("tab", { name: /workflow/i })).not.toBeInTheDocument()
  })

  it("names the rule, wildcards and message for a failed run with a failed_job, hiding the traceback behind a disclosure", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({
      runOverrides: {
        status: "FAILED",
        failed_job: {
          snakemake_job_id: 12,
          rule: "solve_network",
          wildcards: { network: "elec", clusters: "37" },
          error_message: "infeasible problem",
          traceback: "Traceback (most recent call last):\n  boom",
        },
      },
    })
    await loaded()

    expect(await screen.findByText("solve_network")).toBeInTheDocument()
    expect(screen.getByText(/network=elec/)).toBeInTheDocument()
    expect(screen.getByText(/clusters=37/)).toBeInTheDocument()
    expect(screen.getByText("infeasible problem")).toBeInTheDocument()
    // The traceback is present but not shown until the disclosure opens.
    expect(screen.queryByText(/Traceback \(most recent call last\)/)).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /traceback/i }))
    expect(await screen.findByText(/Traceback \(most recent call last\)/)).toBeInTheDocument()
  })

  it("shows the run's error text for a failed run with only error set", async () => {
    setup({ runOverrides: { status: "FAILED", error: "workflow could not be parsed" } })
    await loaded()
    expect(await screen.findByText("workflow could not be parsed")).toBeInTheDocument()
  })

  it("falls back to the generic failure line when a failed run has neither error nor failed_job", async () => {
    setup({ runOverrides: { status: "FAILED" } })
    await loaded()
    expect(
      await screen.findByText(/failed without reporting a rule error/i),
    ).toBeInTheDocument()
  })

  it("writes the section into the tab's state on a section click", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup()
    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    expect(tabState()).toMatchObject({ section: "outputs" })
    expect(screen.getByRole("tab", { name: /outputs/i })).toHaveAttribute("aria-selected", "true")
  })

  it("keeps the open log across a switch to Jobs and back, the tab holding section:logs throughout", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup() // a live run, defaulting to Logs
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()

    await userEvent.click(await screen.findByRole("button", { name: /show the log of 2 jobs · depth 0, per_sample/i }))
    expect(screen.getByRole("region", { name: "Log" })).toBeInTheDocument()

    await userEvent.click(screen.getByRole("tab", { name: /jobs/i }))
    await userEvent.click(screen.getByRole("tab", { name: /logs/i }))

    expect(await screen.findByRole("region", { name: "Log" })).toBeInTheDocument()
    expect(tabState()).toMatchObject({ section: "logs", "section:logs": { log: { depth: 0 } } })
  })
})

const OTHER_ID = "22222222-2222-2222-2222-222222222222"

const summary = (over: Partial<typeof RUN> = {}) => ({
  id: OTHER_ID,
  workflow: "pypsa-eur",
  has_config_snapshot: true,
  ...over,
})

const openConfigTab = async () => {
  const { default: userEvent } = await import("@testing-library/user-event")
  await loaded()
  await userEvent.click(screen.getByRole("tab", { name: /config/i }))
  return userEvent
}

describe("RunPage outputs tab", () => {
  it("lists the networks this run produced, and the project workdir tree", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED" } })
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, {
      data: [
        { path: "results/networks/base.record", name: "Base", state: "ready", origin: "workflow", run_id: RUN_ID, version: "v1" },
        { path: "networks/other.record", name: "Other", state: "ready", origin: "upload", version: "v1" },
      ],
    })
    // The workdir root is fetched when the outputs section mounts.
    http.route(`/api/v1/projects/${PROJECT_ID}/workdir`, {
      path: "",
      entries: [{ name: "base.nc", path: "base.nc", kind: "file", size: 2048 }],
    })

    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))

    expect(await screen.findByText("Networks from this run")).toBeInTheDocument()
    expect(await screen.findByText("Base")).toBeInTheDocument()
    expect(screen.queryByText("Other")).not.toBeInTheDocument()
    // The produced file shows in the tree with a download, and no promote step.
    expect(await screen.findByText("base.nc")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /actions for base\.nc/i }))
    expect(await screen.findByRole("menuitem", { name: /download/i })).toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /promote to network/i })).not.toBeInTheDocument()
    // The tree mounted at the workdir root, not at some remembered directory.
    const workdirCalls = http.requests.filter((r) => r.path === `/api/v1/projects/${PROJECT_ID}/workdir`)
    expect(workdirCalls.length).toBeGreaterThan(0)
    expect(workdirCalls.every((r) => (new URL(r.url).searchParams.get("path") ?? "") === "")).toBe(true)
  })

  it("shows no networks section for a run that produced none", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED" } })
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PROJECT_ID}/workdir`, { path: "", entries: [] })

    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))

    await screen.findByText("Workdir files")
    expect(screen.queryByText("Networks from this run")).not.toBeInTheDocument()
  })
})

describe("RunPage config tab", () => {
  it("defaults to the deviations lens and renders paths, default and current", async () => {
    vi.mocked(useRunConfig).mockImplementation(((id?: string) =>
      id === RUN_ID ? cfg({ data: "run:\n  co2limit: 0" }) : cfg({})) as typeof useRunConfig)
    vi.mocked(useRunConfigDeviations).mockReturnValue(
      dev({
        data: {
          base_sha: "abcdef1234",
          configfile: "config/test.yaml",
          default_config_path: "config/default.yaml",
          deviations: [{ path: "solving.solver.name", default: "glpk", current: "gurobi" }],
        },
      }),
    )
    setup({ runOverrides: { status: "COMPLETED" } })
    await openConfigTab()

    // The deviation, not the raw file, is what shows by default.
    expect(await screen.findByText("solving.solver.name")).toBeInTheDocument()
    expect(screen.getByText('"glpk"')).toBeInTheDocument()
    expect(screen.getByText('"gurobi"')).toBeInTheDocument()
    expect(screen.queryByTestId("config-file")).not.toBeInTheDocument()

    // The toggle lives in the Config toolbar, Deviations pressed by default.
    const toggle = screen.getByRole("group", { name: "Config view" })
    expect(within(toggle).getByRole("button", { name: "Deviations" })).toHaveAttribute("data-pressed")
    expect(within(toggle).getByRole("button", { name: "Raw" })).not.toHaveAttribute("data-pressed")
  })

  it("switches to the raw snapshot on the Raw lens, and the choice survives leaving for Logs and back", async () => {
    vi.mocked(useRunConfig).mockImplementation(((id?: string) =>
      id === RUN_ID ? cfg({ data: "run:\n  co2limit: 0" }) : cfg({})) as typeof useRunConfig)
    vi.mocked(useRunConfigDeviations).mockReturnValue(
      dev({
        data: {
          base_sha: "abcdef1234",
          configfile: "config/test.yaml",
          default_config_path: "config/default.yaml",
          deviations: [],
        },
      }),
    )
    setup({ runOverrides: { status: "COMPLETED" } })
    const userEvent = await openConfigTab()

    await userEvent.click(screen.getByRole("button", { name: /raw/i }))
    expect(await screen.findByTestId("config-file")).toHaveTextContent("co2limit")

    await userEvent.click(screen.getByRole("tab", { name: /logs/i }))
    await userEvent.click(screen.getByRole("tab", { name: /config/i }))

    expect(await screen.findByTestId("config-file")).toHaveTextContent("co2limit")
    expect(screen.getByRole("button", { name: "Raw" })).toHaveAttribute("data-pressed")
    // The tab's own state, not just the rendered lens, holds the choice.
    expect(tabState()).toMatchObject({ "section:config": { lens: "raw" } })
  })

  it("falls back to the raw view with the lens hidden when deviations 404", async () => {
    vi.mocked(useRunConfig).mockImplementation(((id?: string) =>
      id === RUN_ID ? cfg({ data: "run:\n  co2limit: 0" }) : cfg({})) as typeof useRunConfig)
    // noDeviations() from beforeEach already answers 404 here.
    setup({ runOverrides: { status: "COMPLETED" } })
    await openConfigTab()

    expect(await screen.findByTestId("config-file")).toHaveTextContent("co2limit")
    // The lens toggle is absent, so there is no Deviations control to click.
    expect(screen.queryByRole("button", { name: /deviations/i })).not.toBeInTheDocument()
  })

  it("falls back to the raw view instead of hanging when deviations 500", async () => {
    vi.mocked(useRunConfig).mockImplementation(((id?: string) =>
      id === RUN_ID ? cfg({ data: "run:\n  co2limit: 0" }) : cfg({})) as typeof useRunConfig)
    vi.mocked(useRunConfigDeviations).mockReturnValue(dev({ error: new ApiError(500, "boom") }))
    setup({ runOverrides: { status: "COMPLETED" } })
    await openConfigTab()

    // A non-404 error degrades the lens to raw, never a perpetual spinner.
    expect(await screen.findByTestId("config-file")).toHaveTextContent("co2limit")
    expect(screen.queryByRole("button", { name: /deviations/i })).not.toBeInTheDocument()
  })

  it("shows the empty state for a run without a snapshot", async () => {
    vi.mocked(useRunConfig).mockImplementation(((id?: string) =>
      id === RUN_ID
        ? cfg({ error: new ApiError(404, "No config snapshot") })
        : cfg({})) as typeof useRunConfig)
    setup({ runOverrides: { status: "COMPLETED" } })
    await openConfigTab()

    expect(await screen.findByText(/no config snapshot/i)).toBeInTheDocument()
    expect(screen.queryByTestId("config-file")).not.toBeInTheDocument()
  })

  it("diffs against another snapshotted run", async () => {
    vi.mocked(useRunConfig).mockImplementation(((id?: string) =>
      id === RUN_ID
        ? cfg({ data: "run:\n  co2limit: 0" })
        : id === OTHER_ID
          ? cfg({ data: "run:\n  co2limit: 100" })
          : cfg({})) as typeof useRunConfig)
    setup({
      runOverrides: { status: "COMPLETED" },
      runsList: [
        summary({ id: RUN_ID }), // the current run, never offered against itself
        summary({ id: OTHER_ID }), // a candidate
        summary({ id: "33333333-3333-3333-3333-333333333333", has_config_snapshot: false }),
        summary({ id: "44444444-4444-4444-4444-444444444444" }), // another candidate
      ],
    })
    const userEvent = await openConfigTab()

    // Every other snapshotted run of the project is offered, the current run
    // and the one without a snapshot are not.
    await userEvent.click(
      await screen.findByRole("combobox", { name: "Compare with another run" }),
    )
    const options = await screen.findAllByRole("option")
    expect(options).toHaveLength(2)
    await userEvent.click(screen.getByRole("option", { name: /22222222/ }))

    const diff = await screen.findByTestId("config-diff")
    expect(diff).toBeInTheDocument()
    // The diff carries both runs, the compared one as the old side and this one as new.
    expect(screen.getByTestId("diff-old")).toHaveTextContent("22222222")
    expect(screen.getByTestId("diff-new")).toHaveTextContent("11111111")
  })

  it("hides the toggle once a compare run is selected, and restores it when compare clears", async () => {
    vi.mocked(useRunConfig).mockImplementation(((id?: string) =>
      id === RUN_ID
        ? cfg({ data: "run:\n  co2limit: 0" })
        : id === OTHER_ID
          ? cfg({ data: "run:\n  co2limit: 100" })
          : cfg({})) as typeof useRunConfig)
    vi.mocked(useRunConfigDeviations).mockReturnValue(
      dev({
        data: {
          base_sha: "abcdef1234",
          configfile: "config/test.yaml",
          default_config_path: "config/default.yaml",
          deviations: [],
        },
      }),
    )
    setup({
      runOverrides: { status: "COMPLETED" },
      runsList: [summary({ id: RUN_ID }), summary({ id: OTHER_ID })],
    })
    const userEvent = await openConfigTab()

    expect(screen.getByRole("button", { name: "Deviations" })).toBeInTheDocument()

    await userEvent.click(
      await screen.findByRole("combobox", { name: "Compare with another run" }),
    )
    await userEvent.click(await screen.findByRole("option", { name: /22222222/ }))

    expect(await screen.findByTestId("config-diff")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Deviations" })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /single file/i }))
    expect(await screen.findByRole("button", { name: "Deviations" })).toBeInTheDocument()
  })
})

describe("RunPage duration chip", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("ticks the elapsed time while the run is running", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date("2026-01-01T00:00:30Z"))
    // Forced onto Overview, since a live run otherwise defaults to Logs, and the
    // chip under test lives in Overview's meta line.
    setup({ runOverrides: { started_at: "2026-01-01T00:00:00Z" }, state: { section: "overview" } })

    // RunMetaLine's chip and the Overview Duration tile both read it.
    expect(await screen.findAllByText("30s")).not.toHaveLength(0)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(await screen.findAllByText("35s")).not.toHaveLength(0)
  })

  it("freezes at started to completed once terminal", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date("2026-01-01T05:00:00Z"))
    setup({
      runOverrides: {
        status: "COMPLETED",
        started_at: "2026-01-01T00:00:00Z",
        completed_at: "2026-01-01T01:12:00Z",
      },
    })

    // RunMetaLine's chip and the Overview Duration tile both read it, so more
    // than one match is expected here.
    expect(await screen.findAllByText("1h 12m")).not.toHaveLength(0)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    // A finished run does not keep counting against the wall clock.
    expect(screen.getAllByText("1h 12m")).not.toHaveLength(0)
  })
})
