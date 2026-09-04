/**
 * The runs list refuses to render when runs are off, and the refusal reads
 * differently by deployment: a local install gets an extras hint, a shared
 * server gets the plain "not enabled" line. Both branches are invisible to tsc.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { LIST_META, ME, RUN, VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import RunsListPage from "./RunsListPage"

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
  project_id: null,
  workflow: "https://github.com/org/wf.git",
  git_sha: "abcdef1234",
  git_ref: null,
  git_dirty: false,
  ...patch,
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
