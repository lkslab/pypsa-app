import { act, renderHook, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import type { RunSummary } from "@/lib/api/client"
import { LIST_META, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { useAutoOpenRunsPane } from "./use-auto-open-pane"

const PROJECT_ID = "p1"

const run = (overrides: Partial<RunSummary> = {}): RunSummary => ({
  id: "r1",
  status: "RUNNING",
  kind: "study",
  workflow: "https://github.com/PyPSA/pypsa-eur",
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
  useWorkspaceLayout.setState({ paneRuns: {}, runs: false, activeSessions: {}, subagentSessions: {} })
})

describe("useAutoOpenRunsPane", () => {
  it("remembers runs already present at mount without opening the pane", async () => {
    http.route("/api/v1/runs/", { data: [run()], meta: { ...LIST_META, count: 1, total: 1 } })
    const client = testQueryClient()
    renderHook(() => useAutoOpenRunsPane(PROJECT_ID), { wrapper: wrapper(client) })

    await waitFor(() => expect(http.requests.length).toBeGreaterThan(0))
    expect(useWorkspaceLayout.getState().runs).toBe(false)
    expect(useWorkspaceLayout.getState().paneRuns).toEqual({})
  })

  it("opens the pane for a new live run dispatched from the open chat session", async () => {
    useWorkspaceLayout.setState({ activeSessions: { [PROJECT_ID]: "sess-1" } })
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    const client = testQueryClient()
    renderHook(() => useAutoOpenRunsPane(PROJECT_ID), { wrapper: wrapper(client) })
    await waitFor(() => expect(http.requests.length).toBeGreaterThan(0))

    http.route("/api/v1/runs/", {
      data: [run({ agent_session_id: "sess-1" })],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    await act(async () => {
      await client.refetchQueries()
    })

    await waitFor(() => expect(useWorkspaceLayout.getState().paneRuns[PROJECT_ID]?.active).toBe("r1"))
    expect(useWorkspaceLayout.getState().runs).toBe(true)
  })

  it("opens the pane for a new live run dispatched from the open subagent session", async () => {
    useWorkspaceLayout.setState({ subagentSessions: { [PROJECT_ID]: "sub-1" } })
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    const client = testQueryClient()
    renderHook(() => useAutoOpenRunsPane(PROJECT_ID), { wrapper: wrapper(client) })
    await waitFor(() => expect(http.requests.length).toBeGreaterThan(0))

    http.route("/api/v1/runs/", {
      data: [run({ agent_session_id: "sub-1" })],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    await act(async () => {
      await client.refetchQueries()
    })

    await waitFor(() => expect(useWorkspaceLayout.getState().paneRuns[PROJECT_ID]?.active).toBe("r1"))
  })

  it("never opens the pane for a run from another session", async () => {
    useWorkspaceLayout.setState({ activeSessions: { [PROJECT_ID]: "sess-1" } })
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    const client = testQueryClient()
    renderHook(() => useAutoOpenRunsPane(PROJECT_ID), { wrapper: wrapper(client) })
    await waitFor(() => expect(http.requests.length).toBeGreaterThan(0))

    http.route("/api/v1/runs/", {
      data: [run({ agent_session_id: "someone-elses-session" })],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    await act(async () => {
      await client.refetchQueries()
    })

    expect(useWorkspaceLayout.getState().paneRuns).toEqual({})
    expect(useWorkspaceLayout.getState().runs).toBe(false)
  })

  it("never opens the pane for a run with no dispatching session at all", async () => {
    useWorkspaceLayout.setState({ activeSessions: { [PROJECT_ID]: "sess-1" } })
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    const client = testQueryClient()
    renderHook(() => useAutoOpenRunsPane(PROJECT_ID), { wrapper: wrapper(client) })
    await waitFor(() => expect(http.requests.length).toBeGreaterThan(0))

    http.route("/api/v1/runs/", {
      data: [run({ agent_session_id: null })],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    await act(async () => {
      await client.refetchQueries()
    })

    expect(useWorkspaceLayout.getState().paneRuns).toEqual({})
  })

  it("never opens the pane for a run that first appears already terminal", async () => {
    useWorkspaceLayout.setState({ activeSessions: { [PROJECT_ID]: "sess-1" } })
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    const client = testQueryClient()
    renderHook(() => useAutoOpenRunsPane(PROJECT_ID), { wrapper: wrapper(client) })
    await waitFor(() => expect(http.requests.length).toBeGreaterThan(0))

    http.route("/api/v1/runs/", {
      data: [run({ agent_session_id: "sess-1", status: "COMPLETED" })],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    await act(async () => {
      await client.refetchQueries()
    })

    expect(useWorkspaceLayout.getState().paneRuns).toEqual({})
  })
})
