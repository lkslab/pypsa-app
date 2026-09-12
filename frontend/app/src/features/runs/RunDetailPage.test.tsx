/**
 * The run page decides what a viewer is allowed to do with someone else's run,
 * and the server will refuse anything it gets wrong. The branches that matter —
 * runs switched off, a run you do not own, a run that has already finished —
 * are all invisible to tsc, so they are rendered here.
 */
import { act, render, screen, waitFor } from "@testing-library/react"
import { Route, Routes, useLocation } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { useBreadcrumbStore } from "@/stores/breadcrumb"
import { useDialogStore } from "@/stores/dialogs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import {
  LIST_META,
  ME,
  RUN,
  RUN_JOBS,
  VERSION,
  stubFetch,
  testQueryClient,
  wrapper,
  type FetchStub,
} from "@/test/query-harness"
import { useRunConfig, useRunConfigDeviations } from "@/lib/api/queries"
import { ApiError } from "@/lib/api/client"
import type { ConfigDeviationsResponse } from "@/lib/api/client"
import RunDetailPage from "./RunDetailPage"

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

// The snapshot fetch is the tab's seam, so drive it here rather than through the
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

const run = (overrides: Partial<typeof RUN> = {}) => ({
  ...RUN,
  id: RUN_ID,
  workflow: "pypsa-eur",
  status: "RUNNING" as const,
  started_at: "2026-01-01T00:00:00Z",
  git_ref: "main",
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

/** Surfaces the query string so the section-in-URL tests can read it. */
function Location() {
  const { search } = useLocation()
  return <div data-testid="location">{search}</div>
}

/** Signs in as `username`, with the deployment's runs flag as given. */
const setup = ({
  username = "alice",
  runsEnabled = true,
  permissions = [] as string[],
  runOverrides = {} as Partial<typeof RUN>,
  runMissing = false,
  runsList = [] as Partial<typeof RUN>[],
  path = `/runs/${RUN_ID}`,
  mode = "server" as "server" | "local",
} = {}) => {
  http.route("/api/v1/version/", { ...VERSION, mode, runs_enabled: runsEnabled })
  http.route("/api/v1/auth/me", { ...ME, username, permissions })
  if (runMissing) {
    http.route(`/api/v1/runs/${RUN_ID}`, { detail: "Run not found" }, 404)
  } else {
    http.route(`/api/v1/runs/${RUN_ID}`, run(runOverrides))
  }
  http.route("/api/v1/runs/", { data: runsList.map((r) => ({ ...RUN, ...r })), meta: LIST_META })

  const client = testQueryClient()
  const Wrapper = wrapper(client, [path])
  render(
    <Wrapper>
      <AuthProvider>
        <Routes>
          <Route path="/runs" element={<div>runs list</div>} />
          <Route path="/runs/:runId" element={<RunDetailPage />} />
          <Route path="/projects/:projectId" element={<div>project workspace</div>} />
        </Routes>
        <Location />
      </AuthProvider>
    </Wrapper>,
  )
  return client
}

describe("RunDetailPage", () => {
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

  it("lands on the Jobs tab with the job id in the URL after Show job", async () => {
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
    // The Jobs tab this navigates to fetches this on mount; job 3 must be in
    // the payload or the tab's own "not in the payload" handling clears the
    // field it is about to assert on.
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await screen.findByText("pypsa-eur")
    await userEvent.click(await screen.findByRole("button", { name: /show job/i }))
    await waitFor(() => {
      const search = screen.getByTestId("location").textContent ?? ""
      expect(search).toContain("section=jobs")
      expect(search).toContain("job=3")
    })
  })

  it("pushes the run title into the breadcrumb once loaded", async () => {
    setup()
    // Nothing yet, never a raw UUID while the run is loading.
    expect(useBreadcrumbStore.getState().segments).toEqual([])
    await screen.findByText("pypsa-eur")
    await waitFor(() => {
      expect(useBreadcrumbStore.getState().segments).toEqual([{ label: "pypsa-eur" }])
    })
  })

  it("reopens the dispatching chat from a run that has a session and a project", async () => {
    setup({ runOverrides: { agent_session_id: "sess-1", project_id: "proj-1" } })
    const { default: userEvent } = await import("@testing-library/user-event")

    await userEvent.click(await screen.findByRole("button", { name: /dispatched from chat/i }))

    expect(await screen.findByText("project workspace")).toBeInTheDocument()
    expect(useWorkspaceLayout.getState().activeSessions["proj-1"]).toBe("sess-1")
    expect(useWorkspaceLayout.getState().chat).toBe(true)
  })

  it("shows no chat link for a run without a session", async () => {
    setup({ runOverrides: { project_id: "proj-1" } })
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

  it("AssignProjectItems reachable via the header overflow menu", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED" } })
    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getByRole("button", { name: /more actions/i }))
    expect(await screen.findByRole("menuitem", { name: /move to project/i })).toBeInTheDocument()
  })

  it("offers neither cancel nor the overflow menu to someone who does not own the run", async () => {
    setup({ username: "bob" })
    await screen.findByText("pypsa-eur")
    expect(screen.queryByRole("button", { name: /cancel/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /more actions/i })).not.toBeInTheDocument()
  })

  it("shows a non-owner the visibility as text rather than a toggle", async () => {
    setup({ username: "bob" })
    await screen.findByText("pypsa-eur")
    expect(screen.queryByRole("button", { name: /private/i })).not.toBeInTheDocument()
    expect(screen.getByText("Private")).toBeInTheDocument()
  })

  it("shows no visibility at all in local mode, which has no one to share with", async () => {
    setup({ mode: "local" })
    await screen.findByText("pypsa-eur")
    expect(screen.queryByRole("button", { name: /private/i })).not.toBeInTheDocument()
    expect(screen.queryByText("Private")).not.toBeInTheDocument()
  })

  it("lets an admin act on a run they do not own", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({
      username: "bob",
      permissions: ["networks:manage_all", "runs:manage_all"],
    })
    await userEvent.click(await screen.findByRole("button", { name: /more actions/i }))
    expect(await screen.findByRole("menuitem", { name: /delete/i })).toBeInTheDocument()
  })

  it("offers the way back to the list for a run that is gone, instead of spinning", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runMissing: true })
    expect(await screen.findByText(/could not load/i)).toBeInTheDocument()
    expect(screen.getByText(/run not found/i)).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /try again/i })).toBeInTheDocument()
    await userEvent.click(screen.getByRole("link", { name: /back to runs/i }))
    expect(await screen.findByText("runs list")).toBeInTheDocument()
  })

  it("renders no Output files card on the overview and never asks for an outputs list", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await screen.findByText("pypsa-eur")
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByText("Output files")).not.toBeInTheDocument()
    expect(http.requests.some((r) => r.path === `/api/v1/runs/${RUN_ID}/outputs`)).toBe(false)
  })

  it("asks before making a private run public", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup()
    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getByRole("button", { name: /private/i }))

    // Exposing a run to everyone on the server is not a one-click action.
    expect(useDialogStore.getState().open).toMatchObject({
      kind: "publishRun",
      id: RUN_ID,
      label: "pypsa-eur",
    })
    expect(http.requests.some((r) => r.method === "PATCH")).toBe(false)
  })

  it("makes a public run private without asking", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { visibility: "public" } })
    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getByRole("button", { name: /public/i }))

    await waitFor(() => {
      const patch = http.requests.find((r) => r.method === "PATCH")
      expect(patch?.body).toMatchObject({ visibility: "private" })
    })
    expect(useDialogStore.getState().open).toBeNull()
  })
})

describe("RunDetailPage sections", () => {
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

  it("honours an explicit ?section=config regardless of status", async () => {
    vi.mocked(useRunConfig).mockImplementation(((id?: string) =>
      id === RUN_ID ? cfg({ data: "run:\n  co2limit: 0" }) : cfg({})) as typeof useRunConfig)
    setup({ path: `/runs/${RUN_ID}?section=config` })
    await screen.findByText("pypsa-eur")
    expect(screen.getByRole("tab", { name: /config/i })).toHaveAttribute("aria-selected", "true")
    expect(await screen.findByTestId("config-file")).toBeInTheDocument()
  })

  it("falls back to the default section for a stale ?section= the retired Workflow tab left behind", async () => {
    setup({
      runOverrides: { status: "COMPLETED" },
      path: `/runs/${RUN_ID}?section=workflow`,
    })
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

  it("writes the chosen section to ?section= without a history entry", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup()
    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    await waitFor(() =>
      expect(screen.getByTestId("location").textContent).toContain("section=outputs"),
    )
  })
})

const OTHER_ID = "22222222-2222-2222-2222-222222222222"

const summary = (over: Partial<typeof RUN> = {}) => ({
  id: OTHER_ID,
  workflow: "pypsa-eur",
  has_config_snapshot: true,
  owner: { id: "u1", username: "alice" },
  ...over,
})

const openConfigTab = async () => {
  const { default: userEvent } = await import("@testing-library/user-event")
  await screen.findByText("pypsa-eur")
  await userEvent.click(screen.getByRole("tab", { name: /config/i }))
  return userEvent
}

describe("RunDetailPage outputs tab", () => {
  it("renders the promoted networks and the project workdir tree", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({
      runOverrides: {
        status: "COMPLETED",
        project_id: "proj-1",
        networks: [{ id: "n1", name: "Base", filename: "base.nc" }],
      },
    })
    // The workdir root is fetched when the outputs section mounts.
    http.route("/api/v1/projects/proj-1/workdir", {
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
    const workdirCalls = http.requests.filter((r) => r.path === "/api/v1/projects/proj-1/workdir")
    expect(workdirCalls.length).toBeGreaterThan(0)
    expect(workdirCalls.every((r) => (new URL(r.url).searchParams.get("path") ?? "") === "")).toBe(true)
  })
})

describe("RunDetailPage config tab", () => {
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

  it("diffs against another of the owner's snapshotted runs", async () => {
    vi.mocked(useRunConfig).mockImplementation(((id?: string) =>
      id === RUN_ID
        ? cfg({ data: "run:\n  co2limit: 0" })
        : id === OTHER_ID
          ? cfg({ data: "run:\n  co2limit: 100" })
          : cfg({})) as typeof useRunConfig)
    setup({
      runOverrides: { status: "COMPLETED" },
      runsList: [
        summary({ id: RUN_ID }), // the current run, offered to nobody
        summary({ id: OTHER_ID }), // the one candidate
        summary({ id: "33333333-3333-3333-3333-333333333333", has_config_snapshot: false }),
        summary({ id: "44444444-4444-4444-4444-444444444444", owner: { id: "u2", username: "bob" } }),
      ],
    })
    const userEvent = await openConfigTab()

    // Only the owner's other snapshotted run is offered.
    await userEvent.click(
      await screen.findByRole("combobox", { name: "Compare with another run" }),
    )
    const options = await screen.findAllByRole("option")
    expect(options).toHaveLength(1)
    await userEvent.click(screen.getByRole("option", { name: /22222222/ }))

    const diff = await screen.findByTestId("config-diff")
    expect(diff).toBeInTheDocument()
    // The diff carries both runs, the compared one as the old side and this one as new.
    expect(screen.getByTestId("diff-old")).toHaveTextContent("22222222")
    expect(screen.getByTestId("diff-new")).toHaveTextContent("11111111")
  })
})

describe("RunDetailPage duration chip", () => {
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
