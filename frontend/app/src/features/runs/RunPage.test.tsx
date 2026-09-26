/**
 * RunPage decides what a viewer is allowed to do with someone else's run, and
 * the server will refuse anything it gets wrong. The branches that matter
 * (runs switched off, a run you do not own, a run that has already finished)
 * are invisible to tsc, so they are rendered here. RunPage is tab content: it
 * reads its run id off the tab it is mounted in and keeps its section and job
 * in that tab's state, so the harness mounts it inside a live tab.
 */
import { useState } from "react"
import { act, render, screen, waitFor } from "@testing-library/react"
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
    setup()
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(screen.getByText(/cluster/)).toBeInTheDocument()
  })

  it("renders the header chip strip with sha and backend", async () => {
    setup()
    await screen.findByText("pypsa-eur")
    expect(screen.getByText("abcdef12")).toBeInTheDocument()
    expect(screen.getByText("cluster")).toBeInTheDocument()
  })

  it("labels the Jobs tile with done/total and the percent as its context line", async () => {
    setup({ runOverrides: { status: "COMPLETED", jobs_finished: 1, total_job_count: 4 } })
    await screen.findByText("pypsa-eur")
    expect(await screen.findByText("1/4")).toBeInTheDocument()
    expect(screen.getByText("25%")).toBeInTheDocument()
  })

  it("shows exit 1 in the header for a nonzero exit code", async () => {
    setup({ runOverrides: { exit_code: 1 } })
    await screen.findByText("pypsa-eur")
    expect(screen.getByText("exit 1")).toBeInTheDocument()
  })

  it("shows no exit code badge for a zero or missing exit code", async () => {
    setup({ runOverrides: { exit_code: 0 } })
    await screen.findByText("pypsa-eur")
    expect(screen.queryByText(/^exit /)).not.toBeInTheDocument()
  })

  it("carries the status reason as the status badge's title", async () => {
    setup({ runOverrides: { status_reason: "cancelled by admin" } })
    await screen.findByText("pypsa-eur")
    expect(screen.getByTitle("cancelled by admin")).toBeInTheDocument()
  })

  it("shows the configfile in the header strip", async () => {
    setup({ runOverrides: { configfile: "config/test/config.validator.yaml" } })
    await screen.findByText("pypsa-eur")
    expect(screen.getByText("config/test/config.validator.yaml")).toBeInTheDocument()
  })

  it("lists skipped paths on the overview when a collect skipped some", async () => {
    setup({
      runOverrides: {
        status: "COMPLETED",
        skipped_paths: ["results/base.nc", "logs/solve.log"],
      },
    })
    await screen.findByText("pypsa-eur")
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.getByText("Kept the project's newer copy")).toBeInTheDocument()
    expect(screen.getByText("results/base.nc")).toBeInTheDocument()
    expect(screen.getByText("logs/solve.log")).toBeInTheDocument()
  })

  it("hides the skipped-paths block when nothing was skipped", async () => {
    setup({ runOverrides: { status: "COMPLETED", skipped_paths: [] } })
    await screen.findByText("pypsa-eur")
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
    await screen.findByText("pypsa-eur")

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
    await screen.findByText("pypsa-eur")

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
    await screen.findByText("pypsa-eur")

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
    await screen.findByText("pypsa-eur")
    await userEvent.click(await screen.findByRole("button", { name: /show job/i }))

    // The drawer is a modal, so Base UI marks the rest of the page inert.
    // Assert on the tab's own state, not the now-hidden tablist.
    expect(await screen.findByRole("heading", { name: "write_output" })).toBeInTheDocument()
    expect(tabState()).toMatchObject({ section: "jobs", job: "3" })
  })

  it("reopens the dispatching chat on the session that owns it, without navigating away", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { agent_session_id: "sess-1" } })

    await userEvent.click(await screen.findByRole("button", { name: /dispatched from chat/i }))

    expect(useWorkspaceLayout.getState().activeSessions[PROJECT_ID]).toBe("sess-1")
    expect(useWorkspaceLayout.getState().chat).toBe(true)
    // Still on the run's own header, nothing to navigate away to.
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
  })

  it("shows no chat link for a run without a session", async () => {
    setup()
    await screen.findByText("pypsa-eur")
    expect(screen.queryByRole("button", { name: /dispatched from chat/i })).not.toBeInTheDocument()
  })

  it("shows Cancel visible while running, keeping Delete behind the overflow menu", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup()
    expect(await screen.findByRole("button", { name: /^cancel$/i })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /run again/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^delete$/i })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /more actions/i }))
    expect(await screen.findByRole("menuitem", { name: /delete/i })).toBeInTheDocument()
  })

  it("drops Cancel once the run is terminal and offers no rerun", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await screen.findByText("pypsa-eur")
    expect(screen.queryByRole("button", { name: /^cancel$/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /run again/i })).not.toBeInTheDocument()
  })

  it("Delete run reachable via the header overflow menu", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED" } })
    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getByRole("button", { name: /more actions/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: /delete/i }))

    expect(useDialogStore.getState().open).toMatchObject({ kind: "deleteRun", id: RUN_ID })
  })

  it("offers neither cancel nor the overflow menu to a viewer", async () => {
    setup({ runOverrides: { effective_role: "viewer" } })
    await screen.findByText("pypsa-eur")
    expect(screen.queryByRole("button", { name: /cancel/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /more actions/i })).not.toBeInTheDocument()
  })

  it("offers cancel and delete to an editor", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { effective_role: "editor" } })
    expect(await screen.findByRole("button", { name: /^cancel$/i })).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /more actions/i }))
    expect(await screen.findByRole("menuitem", { name: /delete/i })).toBeInTheDocument()
  })

  it("acts on a run reached only through the admin role, same as an owner", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED", effective_role: "owner" } })
    await userEvent.click(await screen.findByRole("button", { name: /more actions/i }))
    expect(await screen.findByRole("menuitem", { name: /delete/i })).toBeInTheDocument()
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
    await screen.findByText("pypsa-eur")

    // The confirm dialog shares the page's own query client, the same as the
    // real app does through its one QueryClientProvider. It closes itself on
    // success (mirroring AppDialogs).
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
    await screen.findByText("pypsa-eur")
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
    await screen.findByText("pypsa-eur")
    await waitFor(() => {
      const list = http.requests.find((r) => r.path === "/api/v1/runs/")
      const filter = list && new URL(list.url).searchParams.get("filter_q")
      expect(filter).toContain('"project"')
      expect(filter).toContain(PROJECT_ID)
    })
  })
})

describe("RunPage sections", () => {
  it("shows the workflow name and status badge in the identity bar", async () => {
    setup()
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(screen.getByText("Running")).toBeInTheDocument()
  })

  it("shows a Baseline badge for a baseline run", async () => {
    setup({ runOverrides: { kind: "baseline" } })
    await screen.findByText("pypsa-eur")
    expect(screen.getByText("Baseline")).toBeInTheDocument()
  })

  it("shows no Baseline badge for a study run", async () => {
    setup({ runOverrides: { kind: "study" } })
    await screen.findByText("pypsa-eur")
    expect(screen.queryByText("Baseline")).not.toBeInTheDocument()
  })

  it("shows a Bundle badge for a bundle run", async () => {
    setup({ runOverrides: { kind: "bundle" } })
    await screen.findByText("pypsa-eur")
    expect(screen.getByText("Bundle")).toBeInTheDocument()
  })

  it("shows no Bundle badge for a study run", async () => {
    setup({ runOverrides: { kind: "study" } })
    await screen.findByText("pypsa-eur")
    expect(screen.queryByText("Bundle")).not.toBeInTheDocument()
  })

  it("renders the section tabs, Jobs after Overview, in order", async () => {
    setup()
    await screen.findByText("pypsa-eur")
    const tabs = screen.getAllByRole("tab").map((t) => t.textContent)
    expect(tabs).toEqual(["Overview", "Jobs", "Logs", "Outputs", "Config"])
    expect(screen.queryByRole("tab", { name: /workflow/i })).not.toBeInTheDocument()
  })

  it("lands a live run on Logs", async () => {
    setup()
    await screen.findByText("pypsa-eur")
    expect(screen.getByRole("tab", { name: /logs/i })).toHaveAttribute("aria-selected", "true")
  })

  it("lands a finished run on Overview", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await screen.findByText("pypsa-eur")
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
  })

  it("honours a stored config section regardless of status", async () => {
    vi.mocked(useRunConfig).mockImplementation(((id?: string) =>
      id === RUN_ID ? cfg({ data: "run:\n  co2limit: 0" }) : cfg({})) as typeof useRunConfig)
    setup({ state: { section: "config" } })
    await screen.findByText("pypsa-eur")
    expect(screen.getByRole("tab", { name: /config/i })).toHaveAttribute("aria-selected", "true")
    expect(await screen.findByTestId("config-file")).toBeInTheDocument()
  })

  it("falls back to the default section for a stale section the retired Workflow tab left behind", async () => {
    setup({ runOverrides: { status: "COMPLETED" }, state: { section: "workflow" } })
    await screen.findByText("pypsa-eur")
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
    await screen.findByText("pypsa-eur")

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
    await screen.findByText("pypsa-eur")
    expect(await screen.findByText("workflow could not be parsed")).toBeInTheDocument()
  })

  it("falls back to the generic failure line when a failed run has neither error nor failed_job", async () => {
    setup({ runOverrides: { status: "FAILED" } })
    await screen.findByText("pypsa-eur")
    expect(
      await screen.findByText(/failed without reporting a rule error/i),
    ).toBeInTheDocument()
  })

  it("writes the section into the tab's state on a section click", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup()
    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    expect(tabState()).toMatchObject({ section: "outputs" })
    expect(screen.getByRole("tab", { name: /outputs/i })).toHaveAttribute("aria-selected", "true")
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
  await screen.findByText("pypsa-eur")
  await userEvent.click(screen.getByRole("tab", { name: /config/i }))
  return userEvent
}

describe("RunPage outputs tab", () => {
  it("renders the promoted networks and the project workdir tree", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({
      runOverrides: {
        status: "COMPLETED",
        networks: [{ id: "n1", name: "Base", filename: "base.nc" }],
      },
    })
    // The workdir root is fetched when the outputs section mounts.
    http.route(`/api/v1/projects/${PROJECT_ID}/workdir`, {
      path: "",
      entries: [{ name: "base.nc", path: "base.nc", kind: "file", size: 2048 }],
    })

    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))

    expect(await screen.findByText("Promoted networks")).toBeInTheDocument()
    // The produced network file shows in the tree and offers to be promoted.
    expect(await screen.findByText("base.nc")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /actions for base\.nc/i }))
    expect(await screen.findByRole("menuitem", { name: /promote to network/i })).toBeInTheDocument()
    // The tree mounted at the workdir root, not at some remembered directory.
    const workdirCalls = http.requests.filter((r) => r.path === `/api/v1/projects/${PROJECT_ID}/workdir`)
    expect(workdirCalls.length).toBeGreaterThan(0)
    expect(workdirCalls.every((r) => (new URL(r.url).searchParams.get("path") ?? "") === "")).toBe(true)
  })

  it("hides Promote from a viewer, whose call would only 403", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({
      runOverrides: { status: "COMPLETED", effective_role: "viewer" },
    })
    http.route(`/api/v1/projects/${PROJECT_ID}/workdir`, {
      path: "",
      entries: [{ name: "base.nc", path: "base.nc", kind: "file", size: 2048 }],
    })

    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))

    await userEvent.click(await screen.findByRole("button", { name: /actions for base\.nc/i }))
    expect(await screen.findByRole("menu")).toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /promote to network/i })).not.toBeInTheDocument()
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
  })

  it("switches to the raw snapshot on the Raw lens", async () => {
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

    // Every other snapshotted run of the project is offered; the current run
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
})

describe("RunPage duration chip", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("ticks the elapsed time while the run is running", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date("2026-01-01T00:00:30Z"))
    setup({ runOverrides: { started_at: "2026-01-01T00:00:00Z" } })

    expect(await screen.findByText("30s")).toBeInTheDocument()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(await screen.findByText("35s")).toBeInTheDocument()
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

    // The header chip and the Overview Duration tile both read it, so more
    // than one match is expected here.
    expect(await screen.findAllByText("1h 12m")).not.toHaveLength(0)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    // A finished run does not keep counting against the wall clock.
    expect(screen.getAllByText("1h 12m")).not.toHaveLength(0)
  })
})
