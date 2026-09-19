/**
 * The badge and auto-reveal come from the server-backed task list, not
 * RunsBadge or a client store, so data survives a remount.
 */
import { act } from "react"
import { render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { LIST_META, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { keys } from "@/lib/api/queries"
import { useShellStore } from "@/stores/shell"
import { TasksPopover } from "./TasksPopover"

// ScrollArea (the tool's list body) asks the viewport for its animations, which jsdom lacks.
Element.prototype.getAnimations ??= () => []

afterEach(() => vi.unstubAllGlobals())

beforeEach(() => {
  useShellStore.setState({ tasksOpen: false })
})

const PROGRESS_TASK = {
  task_id: "t1",
  label: "Importing network",
  state: "PROGRESS" as const,
  created_at: "2026-01-01T00:00:00Z",
  monitored: false,
}

const SUCCESS_TASK = {
  task_id: "t2",
  label: "Exported report",
  state: "SUCCESS" as const,
  created_at: "2026-01-01T00:00:00Z",
  monitored: false,
}

describe("TasksPopover badge", () => {
  it("counts only running tasks, not settled ones", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/tasks/", {
      data: [PROGRESS_TASK, SUCCESS_TASK],
      meta: { ...LIST_META, count: 2, total: 2 },
    })
    render(<TasksPopover expanded />, { wrapper: wrapper(testQueryClient()) })

    expect(await screen.findByText("1")).toBeInTheDocument()
  })
})

describe("TasksPopover auto-reveal", () => {
  it("opens once when a task starts during the session (0 -> 1 across two responses)", async () => {
    const fetch = stubFetch()
    const firstResponse = { data: [SUCCESS_TASK], meta: { ...LIST_META, count: 1, total: 1 } }
    // The queued reply always answers the very first request, deterministically,
    // so the standing route below only ever answers the later, post-invalidate
    // request; nothing here races the initial fetch.
    fetch.reply(firstResponse)
    fetch.route("/api/v1/tasks/", { data: [PROGRESS_TASK], meta: { ...LIST_META, count: 1, total: 1 } })
    const client = testQueryClient()
    render(<TasksPopover expanded />, { wrapper: wrapper(client) })

    // First response has no running task: nothing to reveal yet.
    await waitFor(() => expect(client.getQueryData(keys.tasks())).toEqual(firstResponse))
    expect(useShellStore.getState().tasksOpen).toBe(false)

    // A task starts: the next poll's response now carries a running task.
    await act(async () => {
      await client.invalidateQueries({ queryKey: keys.tasks() })
    })

    await waitFor(() => expect(useShellStore.getState().tasksOpen).toBe(true))
  })

  it("stays closed when there is no running task", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/tasks/", { data: [SUCCESS_TASK], meta: { ...LIST_META, count: 1, total: 1 } })
    render(<TasksPopover expanded />, { wrapper: wrapper(testQueryClient()) })

    await screen.findByText("Tasks")
    expect(useShellStore.getState().tasksOpen).toBe(false)
  })

  it("does not auto-open on a fresh mount whose first response already has a running task", async () => {
    // Simulates a hard reload: the popover mounts fresh and the very first
    // response already shows a task in flight. That is not a task "starting"
    // from this session's point of view, so it must not reveal unbidden.
    const fetch = stubFetch()
    fetch.route("/api/v1/tasks/", { data: [PROGRESS_TASK], meta: { ...LIST_META, count: 1, total: 1 } })
    render(<TasksPopover expanded />, { wrapper: wrapper(testQueryClient()) })

    await screen.findByText("1")
    expect(useShellStore.getState().tasksOpen).toBe(false)
  })
})

describe("TasksPopover remount", () => {
  it("keeps showing the count after remounting, since the data lives in the query cache", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/tasks/", { data: [PROGRESS_TASK], meta: { ...LIST_META, count: 1, total: 1 } })
    const client = testQueryClient()

    const { unmount } = render(<TasksPopover expanded />, { wrapper: wrapper(client) })
    expect(await screen.findByText("1")).toBeInTheDocument()
    unmount()

    render(<TasksPopover expanded />, { wrapper: wrapper(client) })
    expect(await screen.findByText("1")).toBeInTheDocument()
  })
})
