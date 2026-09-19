/**
 * The tasks tool merges the server task list with the shell's non-terminal
 * runs into one feed. These tests exercise both row kinds and the cancel
 * affordances, without asserting on the confirm dialogs themselves.
 */
import type { QueryClient } from "@tanstack/react-query"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { LIST_META, RUN, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import TasksTool from "./TasksTool"

// ScrollArea asks the viewport for its animations, which jsdom lacks.
Element.prototype.getAnimations ??= () => []

const showDialog = vi.fn()
vi.mock("@/stores/dialogs", () => ({ showDialog: (...args: unknown[]) => showDialog(...args) }))

let authState = { runsEnabled: true }
vi.mock("@/stores/auth", () => ({ useAuth: () => authState }))

afterEach(() => vi.unstubAllGlobals())

beforeEach(() => {
  authState = { runsEnabled: true }
  showDialog.mockClear()
})

function renderTool(client: QueryClient = testQueryClient()) {
  return render(<TasksTool />, { wrapper: wrapper(client) })
}

const TASK = {
  task_id: "t1",
  label: "Importing network",
  state: "PROGRESS" as const,
  created_at: "2026-01-01T00:00:00Z",
  monitored: false,
}

describe("TasksTool", () => {
  it("shows an empty state when there are no tasks or runs", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/tasks/", { data: [], meta: LIST_META })
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    renderTool()

    expect(await screen.findByText("No tasks yet.")).toBeInTheDocument()
  })

  it("shows a running task with a spinner and cancels it through the dialog store", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/tasks/", { data: [TASK], meta: { ...LIST_META, count: 1, total: 1 } })
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    renderTool()

    expect(await screen.findByText("Importing network")).toBeInTheDocument()
    const cancel = screen.getByLabelText("Cancel task")
    await userEvent.click(cancel)
    expect(showDialog).toHaveBeenCalledWith({
      kind: "cancelTask",
      id: "t1",
      label: "Importing network",
    })
  })

  it("shows the error text on a failed task and offers no cancel button", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/tasks/", {
      data: [{ ...TASK, state: "FAILURE" as const, error: "boom" }],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    renderTool()

    expect(await screen.findByText("boom")).toBeInTheDocument()
    expect(screen.queryByLabelText("Cancel task")).not.toBeInTheDocument()
  })

  it("marks a monitored task as watched by the assistant", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/tasks/", {
      data: [{ ...TASK, monitored: true }],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    renderTool()

    expect(await screen.findByLabelText("Watched by the assistant")).toBeInTheDocument()
  })

  it("shows a non-terminal run with its status badge and links into the project", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/tasks/", { data: [], meta: LIST_META })
    fetch.route("/api/v1/runs/", {
      data: [{ ...RUN, id: "r1", project_id: "p1", status: "RUNNING", configfile: "config.yaml" }],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    renderTool()

    const link = await screen.findByRole("link")
    expect(link).toHaveAttribute("href", "/projects/p1/runs/r1")
    expect(screen.getByText("config.yaml")).toBeInTheDocument()
    expect(screen.getByText("Running")).toBeInTheDocument()
  })
})
