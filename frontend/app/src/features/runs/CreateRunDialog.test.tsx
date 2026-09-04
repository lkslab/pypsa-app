/**
 * Launching a run is the app's most consequential write, and the dialog is where
 * the form the user filled in becomes the request body. Rendered here so a
 * renamed field or a handler that stops firing shows up as a failure rather than
 * as a run that quietly launches with the wrong configuration.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  LIST_META,
  recordInvalidations,
  stubFetch,
  testQueryClient,
  wrapper,
  type FetchStub,
} from "@/test/query-harness"
import { runTask } from "@/lib/api/tasks"
import { useShellStore } from "@/stores/shell"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { CreateRunDialog } from "./CreateRunDialog"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

// Runs the queue call straight through, so the POST stays observable without a poll loop.
vi.mock("@/lib/api/tasks", () => ({
  runTask: vi.fn(async (_label: string, queue: () => Promise<unknown>) => queue()),
}))

const taskRunner = vi.mocked(runTask)

let http: FetchStub

const BACKEND = { id: "b1", name: "cluster", is_active: true }
const PROJECT = {
  id: "p1",
  user_id: "u1",
  name: "Grid study",
  visibility: "private" as const,
  path_missing: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  workflow_url: null,
}

/** The query keys invalidated so far, for assertions. */
const keys = (invalidated: unknown[][]) => invalidated.map((k) => JSON.stringify(k))

beforeEach(() => {
  http = stubFetch()
  // The dialog fetches the user's backends on open. The server refuses a launch
  // when this list is empty, so the normal case has one.
  http.route("/api/v1/runs/backends", [BACKEND])
  // Runs belong to a project; the dialog needs one selectable and prefilled.
  http.route("/api/v1/projects/", { data: [PROJECT], meta: { ...LIST_META, count: 1, total: 1 } })
  useWorkspaceLayout.setState({ currentProjectId: "p1" })
  useShellStore.setState({ tasksOpen: false })
  taskRunner.mockClear()
})

/** Where the app navigated to, readable from assertions. */
function LocationProbe() {
  return <div data-testid="location">{useLocation().pathname}</div>
}

const setup = (props: Partial<Parameters<typeof CreateRunDialog>[0]> = {}) => {
  const onOpenChange = vi.fn()
  const client = testQueryClient()
  const invalidated = recordInvalidations(client)
  const Wrapper = wrapper(client)
  render(
    <Wrapper>
      <CreateRunDialog open onOpenChange={onOpenChange} {...props} />
      <LocationProbe />
    </Wrapper>,
  )
  return { onOpenChange, invalidated }
}

const launch = () => screen.getByRole("button", { name: /launch run/i })

/** The POST the dialog sent, once one has been made. */
const posted = () => http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/runs/")

/** The workspace clone POST, once one has been made. */
const clonePosted = () =>
  http.requests.find(
    (r) => r.method === "POST" && r.path === "/api/v1/projects/p1/workspace",
  )

describe("CreateRunDialog", () => {
  it("shows the form", () => {
    setup()
    expect(screen.getByRole("heading", { name: "Launch run" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /launch run/i })).toBeInTheDocument()
  })

  it("disables the launch until a project is chosen", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "" })
    setup()
    await waitFor(() => expect(launch()).toBeDisabled())
  })

  it("renders no cache or import fields", async () => {
    setup()
    await userEvent.click(screen.getByText("Advanced"))
    expect(screen.queryByText(/cache key/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/cache dirs/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/import networks/i)).not.toBeInTheDocument()
  })

  it("refuses to launch without a workflow, and says so on the field", async () => {
    setup()
    await userEvent.click(launch())
    // Inline rather than a corner toast: the message has to sit with the input
    // it is about.
    const alert = await screen.findByRole("alert")
    expect(alert).toHaveTextContent("Workflow repository URL is required")
    expect(screen.getByPlaceholderText("https://github.com/org/workflow.git")).toHaveAttribute(
      "aria-invalid",
    )
    expect(posted()).toBeUndefined()
  })

  it("clears a field error once the field is edited", async () => {
    setup()
    await userEvent.click(launch())
    await screen.findByRole("alert")
    await userEvent.type(screen.getByPlaceholderText("https://github.com/org/workflow.git"), "x")
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
  })

  it("posts the workflow to a workspace and the project to the run", async () => {
    http.route("/api/v1/projects/p1/workspace", { task_id: "t1", status_url: "/x" }, 202)
    setup()
    await userEvent.type(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
      "https://example.org/wf.git",
    )
    await userEvent.click(launch())

    await waitFor(() => expect(posted()).toBeDefined())
    expect(clonePosted()?.body).toEqual({ workflow: "https://example.org/wf.git" })
    expect(posted()?.body).toMatchObject({
      project_id: "p1",
      visibility: "private",
    })
    // Labelled with the URL, so the task tray reads as "cloning this repo",
    // and revealed rather than left for the user to notice on their own.
    expect(taskRunner.mock.calls[0]?.[0]).toBe("Clone https://example.org/wf.git")
    expect(useShellStore.getState().tasksOpen).toBe(true)
  })

  it("carries the optional fields through to the request", async () => {
    setup()
    await userEvent.type(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
      "https://example.org/wf.git",
    )
    await userEvent.type(screen.getByPlaceholderText("--until solve_all_networks"), "--until solve")
    await userEvent.click(screen.getByRole("switch", { name: "Public run" }))
    await userEvent.click(launch())

    await waitFor(() => expect(posted()).toBeDefined())
    expect(posted()?.body).toMatchObject({
      snakemake_args: ["--until", "solve"],
      visibility: "public",
    })
  })

  it("clones the workflow into a workspace before launching the run, then re-pins the project", async () => {
    http.route("/api/v1/projects/p1/workspace", { task_id: "t1", status_url: "/x" }, 202)
    const { invalidated } = setup()
    await userEvent.type(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
      "https://example.org/wf.git",
    )
    await userEvent.click(launch())

    await waitFor(() => expect(posted()).toBeDefined())
    expect(http.requests.indexOf(clonePosted()!)).toBeLessThan(http.requests.indexOf(posted()!))
    // Invalidates project lists so a dialog still open on this project
    // refetches the now-pinned project before it could retry the clone.
    expect(keys(invalidated)).toContain(`["projects"]`)
  })

  it("skips the workspace clone once the project is already pinned", async () => {
    http.route("/api/v1/projects/", {
      data: [{ ...PROJECT, workflow_url: "https://example.org/wf.git" }],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    setup()
    await userEvent.click(launch())

    await waitFor(() => expect(posted()).toBeDefined())
    expect(clonePosted()).toBeUndefined()
  })

  it("leaves the dialog open when the workspace clone fails", async () => {
    http.route("/api/v1/projects/p1/workspace", { detail: "clone failed" }, 500)
    const { onOpenChange } = setup()
    await userEvent.type(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
      "https://example.org/wf.git",
    )
    await userEvent.click(launch())

    await waitFor(() => expect(clonePosted()).toBeDefined())
    expect(onOpenChange).not.toHaveBeenCalledWith(false)
    expect(posted()).toBeUndefined()
    expect(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
    ).toHaveValue("https://example.org/wf.git")
  })

  it("rejects malformed environment variables before sending anything", async () => {
    setup()
    await userEvent.type(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
      "https://example.org/wf.git",
    )
    await userEvent.click(screen.getByText("Advanced"))
    await userEvent.type(screen.getByLabelText(/environment variables/i), "NOT_A_PAIR")
    await userEvent.click(launch())

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Environment variables must be KEY=value lines",
    )
    expect(posted()).toBeUndefined()
  })

  it("reopens Advanced when the error is hidden inside it", async () => {
    setup()
    await userEvent.type(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
      "https://example.org/wf.git",
    )
    await userEvent.click(screen.getByText("Advanced"))
    await userEvent.type(screen.getByLabelText(/environment variables/i), "NOT_A_PAIR")
    // Collapse it again, so the offending field is off-screen at submit time.
    await userEvent.click(screen.getByText("Advanced"))
    await userEvent.click(launch())

    // A message naming a field the user cannot see is not a message.
    expect(await screen.findByLabelText(/environment variables/i)).toBeVisible()
  })

  it("blocks the launch when the user has no backend", async () => {
    http.route("/api/v1/runs/backends", [])
    setup()
    await waitFor(() => expect(launch()).toBeDisabled())
    expect(screen.getByText(/no compute backend is available/i)).toBeInTheDocument()
  })

  it("prefills from an earlier run when re-running", async () => {
    setup({
      initial: {
        projectId: "p1",
        workflow: "https://example.org/wf.git",
        configfile: "config/test.yaml",
        backendId: "b1",
        snakemakeArgs: "--until solve",
        envVars: "",
        isPublic: false,
      },
    })
    expect(screen.getByPlaceholderText("https://github.com/org/workflow.git")).toHaveValue(
      "https://example.org/wf.git",
    )
    expect(screen.getByPlaceholderText("config/config.yaml")).toHaveValue("config/test.yaml")

    await userEvent.click(launch())
    await waitFor(() => expect(posted()).toBeDefined())
    expect(clonePosted()?.body).toEqual({ workflow: "https://example.org/wf.git" })
    expect(posted()?.body).toMatchObject({
      project_id: "p1",
      configfile: "config/test.yaml",
    })
  })

  it("closes via Cancel without launching anything", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }))

    expect(onOpenChange).toHaveBeenCalledWith(false)
    expect(posted()).toBeUndefined()
  })

  it("closes and navigates to the new run once the launch succeeds", async () => {
    // The standing body answers the POST that launches the run, off the GET schema.
    http.route("/api/v1/runs/", { id: "r7", status: "QUEUED" }, 200)
    const { onOpenChange } = setup()
    await userEvent.type(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
      "https://example.org/wf.git",
    )
    await userEvent.click(launch())

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/runs/r7"))
  })
})
