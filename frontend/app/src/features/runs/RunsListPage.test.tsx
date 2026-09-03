/**
 * The runs list refuses to render when runs are off, and the refusal reads
 * differently by deployment: a local install gets an extras hint, a shared
 * server gets the plain "not enabled" line. Both branches are invisible to tsc.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { AuthProvider } from "@/stores/auth"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import RunsListPage from "./RunsListPage"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const setup = (mode: "local" | "server") => {
  const authEnabled = mode === "server"
  http.route("/api/v1/version/", {
    version: "1.0.0",
    mode,
    auth_enabled: authEnabled,
    runs_enabled: false,
  })
  if (authEnabled) {
    http.route("/api/v1/auth/me", { username: "alice", role: "user", permissions: [] })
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

const runRow = (patch: Partial<Record<string, unknown>> = {}) => ({
  id: "run-1",
  status: "COMPLETED",
  jobs_finished: 1,
  total_job_count: 1,
  backend: { id: "b1", name: "local" },
  project_id: null,
  owner: { username: "alice" },
  created_at: "2026-08-24T00:00:00Z",
  workflow: "https://github.com/org/wf.git",
  git_sha: "abcdef1234",
  git_ref: null,
  git_dirty: false,
  effective_visibility: "private",
  ...patch,
})

describe("RunsListPage dirty marker", () => {
  const setupRows = (rows: unknown[]) => {
    http.route("/api/v1/version/", {
      version: "1.0.0",
      mode: "local",
      auth_enabled: false,
      runs_enabled: true,
    })
    http.route("/api/v1/projects/", { data: [], meta: {} })
    http.route("/api/v1/runs/", {
      data: rows,
      meta: { total: rows.length, statuses: [], backends: [] },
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
    http.route("/api/v1/auth/me", { username: "alice", role: "user", permissions: [] })
    setupRows([runRow()])
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Run actions" })).toBeInTheDocument(),
    )
  })
})
