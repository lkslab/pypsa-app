/**
 * The completion notices skip agent-dispatched runs. Those resume their own
 * chat, so a global toast would be a second, redundant signal. Manual runs
 * still toast on the flip to a terminal status.
 */
import { act, renderHook, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { toast } from "sonner"
import { LIST_META, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { useRunCompletionNotices } from "./use-run-notices"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const RUNS_KEY = ["runs", { limit: 50, sort_by: "created_at", sort_dir: "desc" }]

const run = (overrides: Record<string, unknown> = {}) => ({
  id: "r1",
  status: "RUNNING",
  workflow: "pypsa-eur",
  agent_session_id: null,
  ...overrides,
})

afterEach(() => {
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

function setup(initial: unknown[]) {
  const http = stubFetch()
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  const client = testQueryClient()
  client.setQueryData(RUNS_KEY, { data: initial, meta: {} })
  renderHook(() => useRunCompletionNotices(), { wrapper: wrapper(client) })
  return client
}

describe("useRunCompletionNotices", () => {
  it("toasts a manual run when it finishes", async () => {
    const client = setup([run()])

    act(() => {
      client.setQueryData(RUNS_KEY, { data: [run({ status: "COMPLETED" })], meta: {} })
    })

    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1))
    expect((toast.success as ReturnType<typeof vi.fn>).mock.calls[0][0]).toContain("pypsa-eur")
  })

  it("never toasts an agent-dispatched run, even alongside a manual one", async () => {
    const manual = run({ id: "manual", agent_session_id: null })
    const agent = run({ id: "agent", agent_session_id: "s1" })
    const client = setup([manual, agent])

    act(() => {
      client.setQueryData(RUNS_KEY, {
        data: [{ ...manual, status: "COMPLETED" }, { ...agent, status: "COMPLETED" }],
        meta: {},
      })
    })

    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1))
    // The one toast is the manual run, the agent run never announces itself here.
    expect((toast.success as ReturnType<typeof vi.fn>).mock.calls[0][0]).toContain("pypsa-eur")
    expect(toast.error).not.toHaveBeenCalled()
  })
})
