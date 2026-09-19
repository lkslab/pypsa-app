/**
 * The popover's badge and auto-reveal are driven by the running-task count
 * from the server-backed task list; runs stay on RunsBadge. Data lives in the
 * query cache rather than a client store, so nothing here survives only
 * because a zustand store kept it warm.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { LIST_META, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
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
  it("opens once when the running count leaves zero", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/tasks/", { data: [PROGRESS_TASK], meta: { ...LIST_META, count: 1, total: 1 } })
    render(<TasksPopover expanded />, { wrapper: wrapper(testQueryClient()) })

    await waitFor(() => expect(useShellStore.getState().tasksOpen).toBe(true))
  })

  it("stays closed when there is no running task", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/tasks/", { data: [SUCCESS_TASK], meta: { ...LIST_META, count: 1, total: 1 } })
    render(<TasksPopover expanded />, { wrapper: wrapper(testQueryClient()) })

    await screen.findByText("Tasks")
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
