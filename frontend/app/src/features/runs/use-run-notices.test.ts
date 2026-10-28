/**
 * What a run finishing changes in the shell. The completion toast skips
 * agent-dispatched runs, which resume their own chat; manual runs toast on the
 * flip to a terminal status, and the toast action opens the run's in-project
 * tab. A finished bundle run of the active project opens its results behind
 * the active tab (lkslab/pypsa-app#495): each ready scenario network on its
 * Results, then the run on its Results, once per run.
 */
import { createElement, type ReactNode } from "react"
import { QueryClientProvider } from "@tanstack/react-query"
import { act, renderHook, screen, waitFor } from "@testing-library/react"
import { MemoryRouter, useLocation } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { toast } from "sonner"
import { focusedGroup, groupsOf, openTab, useTabStore } from "@/stores/tabs"
import { LIST_META, NETWORK_ENTRY, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { resetLandedRuns, useRunCompletionNotices } from "./use-run-notices"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const RUNS_KEY = ["runs", { limit: 50, sort_by: "created_at", sort_dir: "desc" }]
const NETWORKS = "/api/v1/projects/p1/networks"
const SOLVED_2030 = "results/networks/solved_2030.record"
const SOLVED_2040 = "results/networks/solved_2040.record"

const run = (overrides: Record<string, unknown> = {}) => ({
  id: "r1",
  status: "RUNNING",
  kind: "study",
  workflow: "pypsa-eur",
  agent_session_id: null,
  project_id: "p1",
  ...overrides,
})

/** A listing entry of run r1's, a ready scenario network unless overridden. */
const produced = (path: string, over: Partial<typeof NETWORK_ENTRY> = {}) => ({
  ...NETWORK_ENTRY,
  path,
  name: path,
  run_id: "r1",
  role: "scenario" as const,
  ...over,
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.getState().setActiveProject("p1")
})

afterEach(() => {
  resetLandedRuns()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

/** Publishes the router location as text, mounted alongside the hook so a
 * test can read where the toast action navigated to. */
function LocationProbe() {
  return createElement("div", { "data-testid": "location" }, useLocation().pathname)
}

function setup(initial: unknown[]) {
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  const client = testQueryClient()
  client.setQueryData(RUNS_KEY, { data: initial, meta: {} })
  renderHook(() => useRunCompletionNotices(), {
    wrapper: ({ children }: { children: ReactNode }) =>
      createElement(
        MemoryRouter,
        null,
        createElement(QueryClientProvider, { client }, children),
        createElement(LocationProbe),
      ),
  })
  return client
}

const tabs = () => groupsOf(useTabStore.getState()).flatMap((g) => g.entries)
const tabKeys = () => tabs().map((e) => e.key)
// react-query notifies observers on a timer, so each flip waits a tick: two
// writes in a row would otherwise reach the hook as one.
const flip = (client: ReturnType<typeof setup>, runs: unknown[]) =>
  act(async () => {
    client.setQueryData(RUNS_KEY, { data: runs, meta: {} })
    await new Promise((resolve) => setTimeout(resolve, 0))
  })

describe("useRunCompletionNotices", () => {
  it("toasts a manual run when it finishes", async () => {
    const client = setup([run()])

    await flip(client, [run({ status: "COMPLETED" })])

    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1))
    expect((toast.success as ReturnType<typeof vi.fn>).mock.calls[0][0]).toContain("pypsa-eur")
  })

  it("never toasts an agent-dispatched run, even alongside a manual one", async () => {
    const manual = run({ id: "manual", agent_session_id: null })
    const agent = run({ id: "agent", agent_session_id: "s1" })
    const client = setup([manual, agent])

    await flip(client, [
      { ...manual, status: "COMPLETED" },
      { ...agent, status: "COMPLETED" },
    ])

    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1))
    // The one toast is the manual run, the agent run never announces itself here.
    expect((toast.success as ReturnType<typeof vi.fn>).mock.calls[0][0]).toContain("pypsa-eur")
    expect(toast.error).not.toHaveBeenCalled()
  })

  it("opens the run's in-project tab from the toast action", async () => {
    const client = setup([run()])

    await flip(client, [run({ status: "COMPLETED" })])

    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1))
    const [, options] = (toast.success as ReturnType<typeof vi.fn>).mock.calls[0]
    act(() => {
      options.action.onClick()
    })

    expect(screen.getByTestId("location")).toHaveTextContent("/projects/p1/runs/r1")
  })
})

describe("useRunCompletionNotices landing a bundle run's results", () => {
  const bundle = (overrides: Record<string, unknown> = {}) => run({ kind: "bundle", ...overrides })

  it("opens each ready scenario network and then the run, all on Results, behind the active tab", async () => {
    http.route(NETWORKS, {
      data: [
        produced(SOLVED_2030),
        produced(SOLVED_2040),
        produced("resources/networks/base.record", { role: "intermediate" }),
        produced("results/networks/late.record", { state: "converting" }),
        produced("results/networks/theirs.record", { run_id: "r9" }),
      ],
    })
    openTab({ kind: "file", path: "config.yaml" })
    const client = setup([bundle()])

    await flip(client, [bundle({ status: "COMPLETED" })])

    await waitFor(() =>
      expect(tabKeys()).toEqual(["file::config.yaml", `network:${SOLVED_2030}`, `network:${SOLVED_2040}`, "run:r1"]),
    )
    expect(focusedGroup(useTabStore.getState()).activeKey).toBe("file::config.yaml")
    expect(tabs().slice(1).map((e) => e.state)).toEqual([
      { section: "results" },
      { section: "results" },
      { section: "results" },
    ])
    // The listing is fetched fresh, not read from a cache that may predate the records.
    expect(http.requests.filter((r) => r.path === NETWORKS)).toHaveLength(1)
  })

  it("lets the first network take an empty editor, the rest and the run behind it", async () => {
    http.route(NETWORKS, { data: [produced(SOLVED_2030), produced(SOLVED_2040)] })
    const client = setup([bundle()])

    await flip(client, [bundle({ status: "COMPLETED" })])

    await waitFor(() => expect(tabKeys()).toHaveLength(3))
    expect(focusedGroup(useTabStore.getState()).activeKey).toBe(`network:${SOLVED_2030}`)
  })

  it("opens an agent-dispatched bundle run's results but does not toast it", async () => {
    http.route(NETWORKS, { data: [produced(SOLVED_2030)] })
    const client = setup([bundle({ agent_session_id: "s1" })])

    await flip(client, [bundle({ agent_session_id: "s1", status: "COMPLETED" })])

    await waitFor(() => expect(tabKeys()).toEqual([`network:${SOLVED_2030}`, "run:r1"]))
    expect(toast.success).not.toHaveBeenCalled()
  })

  it("opens nothing for a failed run, a study run, or another project's run", async () => {
    http.route(NETWORKS, { data: [produced(SOLVED_2030)] })
    const client = setup([
      bundle({ id: "failed" }),
      run({ id: "study" }),
      bundle({ id: "elsewhere", project_id: "p2" }),
    ])

    await flip(client, [
      bundle({ id: "failed", status: "FAILED" }),
      run({ id: "study", status: "COMPLETED" }),
      bundle({ id: "elsewhere", project_id: "p2", status: "COMPLETED" }),
    ])

    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(2))
    expect(tabKeys()).toEqual([])
    expect(http.requests.filter((r) => r.path === NETWORKS)).toHaveLength(0)
  })

  it("does not reopen a tab the user closed once the results landed", async () => {
    http.route(NETWORKS, { data: [produced(SOLVED_2030)] })
    const client = setup([bundle()])

    await flip(client, [bundle({ status: "COMPLETED" })])
    await waitFor(() => expect(tabKeys()).toEqual([`network:${SOLVED_2030}`, "run:r1"]))

    act(() => {
      const s = useTabStore.getState()
      s.close(focusedGroup(s).id, "run:r1")
    })
    expect(tabKeys()).toEqual([`network:${SOLVED_2030}`])

    // The run turns up again mid-flight and completes once more, as a requeued run would.
    await flip(client, [bundle({ status: "RUNNING" })])
    await flip(client, [bundle({ status: "COMPLETED" })])
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(2))
    expect(tabKeys()).toEqual([`network:${SOLVED_2030}`])
  })

  it("announces nothing for a run that was already complete on the first poll", async () => {
    http.route(NETWORKS, { data: [produced(SOLVED_2030)] })
    const client = setup([bundle({ status: "COMPLETED" })])

    await flip(client, [bundle({ status: "COMPLETED" })])

    await waitFor(() => expect(toast.success).not.toHaveBeenCalled())
    expect(tabKeys()).toEqual([])
    expect(http.requests.filter((r) => r.path === NETWORKS)).toHaveLength(0)
  })
})
