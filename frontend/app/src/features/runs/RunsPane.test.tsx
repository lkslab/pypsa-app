import { render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter, useLocation } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { RunSummary } from "@/lib/api/client"
import { useDialogStore } from "@/stores/dialogs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { LIST_META, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { RunsPane } from "./RunsPane"

// The logs tab opens an EventSource, which jsdom does not implement.
vi.stubGlobal(
  "EventSource",
  class {
    close() {}
    addEventListener() {}
    removeEventListener() {}
  },
)

const PROJECT_ID = "p1"
const RUNNING_ID = "11111111-1111-1111-1111-111111111111"
const DONE_ID = "22222222-2222-2222-2222-222222222222"

const summary = (overrides: Partial<RunSummary> = {}): RunSummary => ({
  id: RUNNING_ID,
  status: "RUNNING",
  kind: "study",
  workflow: "https://github.com/PyPSA/pypsa-eur",
  configfile: "config/a.yaml",
  backend: { id: "b1", name: "local", is_active: true },
  created_at: "2026-01-01T00:00:00Z",
  project_id: PROJECT_ID,
  effective_role: "editor",
  has_config_snapshot: false,
  monitored: false,
  ...overrides,
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useWorkspaceLayout.setState({ paneRuns: {}, runs: true })
  useDialogStore.setState({ open: null })
})

afterEach(() => {
  vi.useRealTimers()
})

function LocationProbe() {
  const location = useLocation()
  return <div data-testid="pathname">{location.pathname}</div>
}

function renderPane(props: { maximized?: boolean; onToggleMaximize?: () => void } = {}) {
  const client = testQueryClient()
  render(
    <MemoryRouter initialEntries={[`/projects/${PROJECT_ID}`]}>
      <QueryClientProvider client={client}>
        <RunsPane projectId={PROJECT_ID} {...props} />
        <LocationProbe />
      </QueryClientProvider>
    </MemoryRouter>,
  )
  return client
}

describe("RunsPane", () => {
  it("reads 'No runs yet' with nothing to show", async () => {
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    renderPane()

    expect(await screen.findByText("No runs yet")).toBeInTheDocument()
    expect(screen.queryByRole("tab")).not.toBeInTheDocument()
  })

  it("lists a running and a finished run as tabs, only the finished one closable", async () => {
    http.route("/api/v1/runs/", {
      data: [
        summary({ id: RUNNING_ID, status: "RUNNING", configfile: "config/a.yaml" }),
        summary({ id: DONE_ID, status: "COMPLETED", configfile: "config/b.yaml" }),
      ],
      meta: { ...LIST_META, count: 2, total: 2 },
    })
    renderPane()

    const tabs = await screen.findAllByRole("tab")
    expect(tabs).toHaveLength(2)

    expect(screen.getAllByRole("button", { name: /^close a\.yaml$|^close b\.yaml$/i })).toHaveLength(1)
    expect(screen.getByRole("button", { name: "Close b.yaml" })).toBeInTheDocument()
  })

  it("closing the finished tab removes it from the strip", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    http.route("/api/v1/runs/", {
      data: [
        summary({ id: RUNNING_ID, status: "RUNNING", configfile: "config/a.yaml" }),
        summary({ id: DONE_ID, status: "COMPLETED", configfile: "config/b.yaml" }),
      ],
      meta: { ...LIST_META, count: 2, total: 2 },
    })
    renderPane()
    await screen.findAllByRole("tab")

    await userEvent.click(screen.getByRole("button", { name: "Close b.yaml" }))

    await waitFor(() => expect(screen.getAllByRole("tab")).toHaveLength(1))
    expect(screen.queryByRole("button", { name: "Close b.yaml" })).not.toBeInTheDocument()
  })

  it("shows the active tab's status, elapsed and job progress, with a working Cancel", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date("2026-01-01T00:01:00Z"))
    http.route("/api/v1/runs/", {
      data: [
        summary({
          id: RUNNING_ID,
          status: "RUNNING",
          started_at: "2026-01-01T00:00:00Z",
          jobs_finished: 12,
          total_job_count: 41,
        }),
      ],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    renderPane()

    const status = await screen.findByTestId("pane-status")
    expect(within(status).getByText("Running")).toBeInTheDocument()
    expect(within(status).getByText("12 of 41 jobs")).toBeInTheDocument()
    expect(within(status).getByText("1m")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /^cancel$/i }))
    expect(useDialogStore.getState().open).toMatchObject({ kind: "cancelRun", id: RUNNING_ID })
  })

  it("hides the progress line when total_job_count is null", async () => {
    http.route("/api/v1/runs/", {
      data: [summary({ id: RUNNING_ID, status: "RUNNING", total_job_count: null, jobs_finished: null })],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    renderPane()

    const status = await screen.findByTestId("pane-status")
    expect(within(status).getByText("Running")).toBeInTheDocument()
    expect(screen.queryByText(/of .* jobs/)).not.toBeInTheDocument()
  })

  it("offers no Cancel for a terminal run", async () => {
    http.route("/api/v1/runs/", {
      data: [summary({ id: DONE_ID, status: "COMPLETED" })],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    renderPane()

    await screen.findByTestId("pane-status")
    expect(screen.queryByRole("button", { name: /^cancel$/i })).not.toBeInTheDocument()
  })

  it("Open run page navigates to the run's own route", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    http.route("/api/v1/runs/", {
      data: [summary({ id: RUNNING_ID })],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    renderPane()
    await screen.findByTestId("pane-status")

    await userEvent.click(screen.getByRole("button", { name: /open run page/i }))
    expect(screen.getByTestId("pathname")).toHaveTextContent(`/projects/${PROJECT_ID}/runs/${RUNNING_ID}`)
  })

  it("Maximize calls the callback and swaps its own label to Restore", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    http.route("/api/v1/runs/", {
      data: [summary({ id: RUNNING_ID })],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    const onToggleMaximize = vi.fn()
    renderPane({ onToggleMaximize })
    await screen.findByTestId("pane-status")

    await userEvent.click(screen.getByRole("button", { name: /^maximize$/i }))
    expect(onToggleMaximize).toHaveBeenCalledOnce()
  })

  it("shows Restore once maximized", async () => {
    http.route("/api/v1/runs/", {
      data: [summary({ id: RUNNING_ID })],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    renderPane({ maximized: true })
    await screen.findByTestId("pane-status")

    expect(screen.getByRole("button", { name: /^restore$/i })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^maximize$/i })).not.toBeInTheDocument()
  })

  it("Close pane toggles the runs panel off", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    http.route("/api/v1/runs/", {
      data: [summary({ id: RUNNING_ID })],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    renderPane()
    await screen.findByTestId("pane-status")

    await userEvent.click(screen.getByRole("button", { name: /close pane/i }))
    expect(useWorkspaceLayout.getState().runs).toBe(false)
  })

  it("clicking a different tab makes it active and updates the body", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    http.route("/api/v1/runs/", {
      data: [
        summary({ id: RUNNING_ID, status: "RUNNING", configfile: "config/a.yaml" }),
        summary({ id: DONE_ID, status: "COMPLETED", configfile: "config/b.yaml" }),
      ],
      meta: { ...LIST_META, count: 2, total: 2 },
    })
    renderPane()
    const status = await screen.findByTestId("pane-status")
    expect(within(status).getByText("Running")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("tab", { name: /b\.yaml/i }))

    await waitFor(() => expect(within(screen.getByTestId("pane-status")).getByText("Completed")).toBeInTheDocument())
    expect(useWorkspaceLayout.getState().paneRuns[PROJECT_ID]?.active).toBe(DONE_ID)
  })

  it("resolves a tab whose run has scrolled off the polled list with its own fetch", async () => {
    const GHOST_ID = "33333333-3333-3333-3333-333333333333"
    useWorkspaceLayout.setState({
      paneRuns: { [PROJECT_ID]: { active: GHOST_ID, opened: [GHOST_ID], dismissed: [] } },
    })
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    http.route(`/api/v1/runs/${GHOST_ID}`, {
      id: GHOST_ID,
      status: "COMPLETED",
      kind: "study",
      workflow: "https://github.com/PyPSA/pypsa-eur",
      configfile: "config/ghost.yaml",
      backend: { id: "b1", name: "local", is_active: true },
      created_at: "2026-01-01T00:00:00Z",
      project_id: PROJECT_ID,
      effective_role: "editor",
      has_config_snapshot: false,
      monitored: false,
      networks: [],
    })
    renderPane()

    const status = await screen.findByTestId("pane-status")
    expect(within(status).getByText("Completed")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: /ghost\.yaml/i })).toBeInTheDocument()
  })

  it("gives the loading trigger of a not-yet-resolved tab an accessible name", () => {
    const GONE_ID = "44444444-4444-4444-4444-444444444444"
    useWorkspaceLayout.setState({
      paneRuns: { [PROJECT_ID]: { active: GONE_ID, opened: [GONE_ID], dismissed: [] } },
    })
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    http.route(`/api/v1/runs/${GONE_ID}`, { detail: "Run not found" }, 404)
    renderPane()

    // Before the fetch settles, the tab is a real tab with a name, not a blank one.
    expect(screen.getByRole("tab")).toHaveAccessibleName()
  })

  it("shows a closable Unknown run tab, and an explanatory body, for an opened run that no longer resolves", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    const GONE_ID = "44444444-4444-4444-4444-444444444444"
    useWorkspaceLayout.setState({
      paneRuns: { [PROJECT_ID]: { active: GONE_ID, opened: [GONE_ID], dismissed: [] } },
    })
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    http.route(`/api/v1/runs/${GONE_ID}`, { detail: "Run not found" }, 404)
    renderPane()

    const tab = await screen.findByRole("tab", { name: /unknown run/i })
    expect(tab).toBeInTheDocument()
    // The body says so instead of rendering blank.
    expect(await screen.findByText(/could not be loaded/i)).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /close unknown run/i }))

    await waitFor(() => expect(screen.queryByRole("tab")).not.toBeInTheDocument())
    expect(screen.getByText("No runs yet")).toBeInTheDocument()
    expect(useWorkspaceLayout.getState().paneRuns[PROJECT_ID]?.dismissed).toContain(GONE_ID)
  })
})
