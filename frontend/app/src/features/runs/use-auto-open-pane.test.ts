import { act, renderHook, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import type { RunSummary } from "@/lib/api/client"
import { keys, projectFilterQ } from "@/lib/api/queries"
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

  it("does not seed a switched-to project's baseline from the previous project's placeholder list", async () => {
    const PROJECT_A = "pA"
    const PROJECT_B = "pB"
    useWorkspaceLayout.setState({ activeSessions: { [PROJECT_B]: "sess-1" } })

    // useRuns keeps the previous project's list as placeholder data while the
    // new project's query is in flight (`keepPreviousData`). Route on filter_q
    // so A answers empty and B answers with a run already live and matching
    // B's own session from B's very first real response.
    http.route("/api/v1/runs/", (request) => {
      const filterQ = new URL(request.url).searchParams.get("filter_q") ?? ""
      if (filterQ.includes(PROJECT_B)) {
        return {
          data: [run({ id: "r-b1", project_id: PROJECT_B, agent_session_id: "sess-1" })],
          meta: { ...LIST_META, count: 1, total: 1 },
        }
      }
      return { data: [], meta: LIST_META }
    })

    const client = testQueryClient()
    const { rerender } = renderHook(({ projectId }) => useAutoOpenRunsPane(projectId), {
      wrapper: wrapper(client),
      initialProps: { projectId: PROJECT_A },
    })
    await waitFor(() => expect(http.requests.length).toBeGreaterThan(0))

    rerender({ projectId: PROJECT_B })

    // Let B's own query settle past the placeholder phase before asserting.
    const runsKeyB = keys.runsList({
      filter_q: projectFilterQ(PROJECT_B),
      limit: 50,
      sort_by: "created_at",
      sort_dir: "desc",
    })
    await waitFor(() => {
      const state = client.getQueryState(runsKeyB)
      expect(state?.status).toBe("success")
      expect(state?.fetchStatus).toBe("idle")
    })

    // r-b1 was already there on B's own first real response, so it is this
    // project's baseline, not a newly seen live run - plain navigation must
    // not pop the pane open.
    expect(useWorkspaceLayout.getState().paneRuns).toEqual({})
    expect(useWorkspaceLayout.getState().runs).toBe(false)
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
