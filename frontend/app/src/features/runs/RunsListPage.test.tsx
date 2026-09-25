/**
 * The runs list refuses to render when runs are off, and the refusal reads
 * differently by deployment: a local install gets an extras hint, a shared
 * server gets the plain "not enabled" line. Both branches are invisible to tsc.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { LIST_META, ME, RUN, VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import RunsListPage from "./RunsListPage"

function renderPage(path = "/runs") {
  const Wrapper = wrapper(testQueryClient(), [path])
  return render(
    <Wrapper>
      <AuthProvider>
        <RunsListPage />
      </AuthProvider>
    </Wrapper>,
  )
}

function LocationProbe() {
  const { pathname } = useLocation()
  return <div data-testid="location">{pathname}</div>
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const setup = (mode: "local" | "server") => {
  const authEnabled = mode === "server"
  http.route("/api/v1/version/", { ...VERSION, mode, auth_enabled: authEnabled })
  if (authEnabled) {
    http.route("/api/v1/auth/me", ME)
  }
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <AuthProvider>
        <RunsListPage />
      </AuthProvider>
    </Wrapper>,
  )
}

describe("RunsListPage title", () => {
  it("titles the page All runs with no project facet", async () => {
    http.route("/api/v1/version/", { ...VERSION, mode: "local", auth_enabled: false, runs_enabled: true })
    http.route("/api/v1/projects/", { data: [], meta: LIST_META })
    http.route("/api/v1/runs/", { data: [], meta: { ...LIST_META, statuses: [], backends: [] } })
    renderPage("/runs")
    expect(await screen.findByText("All runs")).toBeInTheDocument()
  })

  it("titles the page Runs when scoped to a project", async () => {
    http.route("/api/v1/version/", { ...VERSION, mode: "local", auth_enabled: false, runs_enabled: true })
    http.route("/api/v1/projects/", { data: [], meta: LIST_META })
    http.route("/api/v1/runs/", { data: [], meta: { ...LIST_META, statuses: [], backends: [] } })
    renderPage("/runs?project=p1")
    expect(await screen.findByText("Runs")).toBeInTheDocument()
    expect(screen.queryByText("All runs")).not.toBeInTheDocument()
  })
})

describe("RunsListPage denied state", () => {
  it("shows the install hint on a local deployment", async () => {
    setup("local")
    await waitFor(() => expect(screen.getByText(/pypsa-app\[runs\]/)).toBeInTheDocument())
    expect(screen.queryByText(/not enabled on this server/)).not.toBeInTheDocument()
  })

  it("shows the server message on a shared deployment", async () => {
    setup("server")
    await waitFor(() => expect(screen.getByText(/not enabled on this server/)).toBeInTheDocument())
    expect(screen.queryByText(/pypsa-app\[runs\]/)).not.toBeInTheDocument()
  })
})

const runRow = (patch: Partial<typeof RUN> = {}) => ({
  ...RUN,
  id: "run-1",
  status: "COMPLETED" as const,
  jobs_finished: 1,
  total_job_count: 1,
  backend: { id: "b1", name: "local", is_active: true },
  project_id: "p1",
  workflow: "https://github.com/org/wf.git",
  git_sha: "abcdef1234",
  git_dirty: false,
  ...patch,
})

describe("RunsListPage navigation", () => {
  it("opens a row in its project's run tab", async () => {
    http.route("/api/v1/version/", { ...VERSION, mode: "local", auth_enabled: false, runs_enabled: true })
    http.route("/api/v1/projects/", { data: [], meta: LIST_META })
    http.route("/api/v1/runs/", {
      data: [runRow()],
      meta: { ...LIST_META, total: 1, count: 1, statuses: [], backends: [] },
    })
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <AuthProvider>
          <RunsListPage />
        </AuthProvider>
        <LocationProbe />
      </Wrapper>,
    )

    await userEvent.click(await screen.findByText("https://github.com/org/wf.git"))
    expect(screen.getByTestId("location")).toHaveTextContent("/projects/p1/runs/run-1")
  })
})

describe("RunsListPage dirty marker", () => {
  const setupRows = (rows: (typeof RUN)[]) => {
    http.route("/api/v1/version/", { ...VERSION, mode: "local", auth_enabled: false, runs_enabled: true })
    http.route("/api/v1/projects/", { data: [], meta: LIST_META })
    http.route("/api/v1/runs/", {
      data: rows,
      meta: { ...LIST_META, total: rows.length, count: rows.length, statuses: [], backends: [] },
    })
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <AuthProvider>
          <RunsListPage />
        </AuthProvider>
      </Wrapper>,
    )
  }

  it("marks a run that executed against a modified tree", async () => {
    setupRows([runRow({ id: "dirty", git_dirty: true })])
    await waitFor(() => expect(screen.getByText("edited")).toBeInTheDocument())
  })

  it("shows no marker on a clean run", async () => {
    setupRows([runRow({ id: "clean", git_dirty: false })])
    await waitFor(() => expect(screen.getByText("abcdef12")).toBeInTheDocument())
    expect(screen.queryByText("edited")).not.toBeInTheDocument()
  })

  it("names the row menu, which is icon-only", async () => {
    // The menu only shows on a run the signed-in user may write to.
    http.route("/api/v1/auth/me", ME)
    setupRows([runRow()])
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Run actions" })).toBeInTheDocument(),
    )
  })
})

/**
 * Runs are the assistant's to start now, so the page offers no launch or rerun.
 * Viewing stays, and so do the lifecycle actions the assistant has no tool for
 * (cancel, delete, publish).
 */
describe("RunsListPage without manual run creation", () => {
  const setupRows = (rows: (typeof RUN)[]) => {
    http.route("/api/v1/version/", { ...VERSION, mode: "local", auth_enabled: false, runs_enabled: true })
    http.route("/api/v1/projects/", { data: [], meta: LIST_META })
    http.route("/api/v1/runs/", {
      data: rows,
      meta: { ...LIST_META, total: rows.length, count: rows.length, statuses: [], backends: [] },
    })
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <AuthProvider>
          <RunsListPage />
        </AuthProvider>
      </Wrapper>,
    )
  }

  it("offers no Launch run action in the header", async () => {
    setupRows([runRow()])
    await waitFor(() => expect(screen.getByText("abcdef12")).toBeInTheDocument())
    expect(screen.queryByRole("button", { name: /launch run/i })).not.toBeInTheDocument()
  })

  it("points the empty state at the assistant instead of a launch button", async () => {
    setupRows([])
    expect(await screen.findByText(/ask the assistant to start a run/i)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /launch run/i })).not.toBeInTheDocument()
  })

  it("keeps cancel on a live run but offers no rerun", async () => {
    // The row menu only shows on a run the signed-in user may write to.
    http.route("/api/v1/auth/me", ME)
    setupRows([runRow({ status: "RUNNING", jobs_finished: 0, total_job_count: 2 })])
    await userEvent.click(await screen.findByRole("button", { name: "Run actions" }))
    expect(await screen.findByRole("menuitem", { name: /cancel/i })).toBeInTheDocument()
    expect(screen.getByRole("menuitem", { name: /delete/i })).toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /run again/i })).not.toBeInTheDocument()
  })

  it("offers delete but no rerun on a finished run", async () => {
    http.route("/api/v1/auth/me", ME)
    setupRows([runRow()])
    await userEvent.click(await screen.findByRole("button", { name: "Run actions" }))
    expect(await screen.findByRole("menuitem", { name: /delete/i })).toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /run again/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /cancel/i })).not.toBeInTheDocument()
  })
})
