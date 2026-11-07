/**
 * The completion notices skip agent-dispatched runs. Those resume their own
 * chat, so a global toast would be a second, redundant signal. Manual runs
 * still toast on the flip to a terminal status, and the toast action opens the
 * run's in-project tab.
 */
import { act, waitFor } from "@testing-library/react"
import { useLocation } from "react-router"
import { describe, expect, it } from "vitest"
import {
  LIST_META,
  clickToastAction,
  renderAppHook,
  stubFetch,
  testQueryClient,
  toasts,
} from "@/test/query-harness"
import { useRunCompletionNotices } from "./use-run-notices"

const RUNS_KEY = ["runs", { limit: 50, sort_by: "created_at", sort_dir: "desc" }]

const run = (overrides: Record<string, unknown> = {}) => ({
  id: "r1",
  status: "RUNNING",
  workflow: "pypsa-eur",
  agent_session_id: null,
  project_id: "p1",
  ...overrides,
})

function setup(initial: unknown[]) {
  const stub = stubFetch()
  stub.route("/api/v1/runs/", { data: [], meta: LIST_META })
  const client = testQueryClient()
  client.setQueryData(RUNS_KEY, { data: initial, meta: {} })
  // The hook reports where the toast action navigated to through the router location.
  const { result } = renderAppHook(
    () => {
      useRunCompletionNotices()
      return useLocation().pathname
    },
    { stub, client },
  )
  return { client, pathname: () => result.current }
}

describe("useRunCompletionNotices", () => {
  it("toasts a manual run when it finishes", async () => {
    const { client } = setup([run()])

    act(() => {
      client.setQueryData(RUNS_KEY, { data: [run({ status: "COMPLETED" })], meta: {} })
    })

    await waitFor(() => expect(toasts()).toHaveLength(1))
    expect(toasts()[0]).toMatchObject({
      kind: "success",
      message: expect.stringContaining("pypsa-eur"),
    })
  })

  it("never toasts an agent-dispatched run, even alongside a manual one", async () => {
    const manual = run({ id: "manual", agent_session_id: null })
    const agent = run({ id: "agent", agent_session_id: "s1" })
    const { client } = setup([manual, agent])

    act(() => {
      client.setQueryData(RUNS_KEY, {
        data: [
          { ...manual, status: "COMPLETED" },
          { ...agent, status: "COMPLETED" },
        ],
        meta: {},
      })
    })

    await waitFor(() => expect(toasts()).toHaveLength(1))
    // The one toast is the manual run, the agent run never announces itself here.
    expect(toasts()[0]).toMatchObject({
      kind: "success",
      message: expect.stringContaining("pypsa-eur"),
    })
    expect(toasts().filter((t) => t.kind === "error")).toEqual([])
  })

  it("opens the run's in-project tab from the toast action", async () => {
    const { client, pathname } = setup([run()])

    act(() => {
      client.setQueryData(RUNS_KEY, { data: [run({ status: "COMPLETED" })], meta: {} })
    })

    await waitFor(() => expect(toasts()).toHaveLength(1))
    expect(toasts()[0]?.action).toBe("Open run")
    act(() => {
      clickToastAction(0)
    })

    expect(pathname()).toBe("/projects/p1/runs/r1")
  })
})
