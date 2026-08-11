/**
 * Launching a run is the app's most consequential write, and the dialog is where
 * the form the user filled in becomes the request body. Rendered here so a
 * renamed field or a handler that stops firing shows up as a failure rather than
 * as a run that quietly launches with the wrong configuration.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useTabStore } from "@/stores/tabs"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { CreateRunDialog } from "./CreateRunDialog"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
const { toast } = await import("sonner")

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  // The dialog fetches the user's backends on open.
  http.route("/api/v1/runs/backends", [])
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
})

const setup = () => {
  const onOpenChange = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <CreateRunDialog open onOpenChange={onOpenChange} />
    </Wrapper>,
  )
  return { onOpenChange }
}

/** The POST the dialog sent, once one has been made. */
const posted = () => http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/runs/")

describe("CreateRunDialog", () => {
  it("shows the form", () => {
    setup()
    expect(screen.getByText("New run")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /launch run/i })).toBeInTheDocument()
  })

  it("refuses to launch without a workflow, and sends nothing", async () => {
    setup()
    await userEvent.click(screen.getByRole("button", { name: /launch run/i }))
    expect(toast.error).toHaveBeenCalledWith("Workflow repository URL is required")
    expect(posted()).toBeUndefined()
  })

  it("posts the workflow the user typed", async () => {
    setup()
    await userEvent.type(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
      "https://example.org/wf.git",
    )
    await userEvent.click(screen.getByRole("button", { name: /launch run/i }))

    await waitFor(() => expect(posted()).toBeDefined())
    expect(posted()?.body).toMatchObject({
      workflow: "https://example.org/wf.git",
      visibility: "private",
    })
  })

  it("carries the optional fields through to the request", async () => {
    setup()
    await userEvent.type(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
      "https://example.org/wf.git",
    )
    await userEvent.type(screen.getByPlaceholderText("main"), "v2")
    await userEvent.type(screen.getByPlaceholderText("--until solve_all_networks"), "--until solve")
    await userEvent.click(screen.getByRole("switch", { name: "Public run" }))
    await userEvent.click(screen.getByRole("button", { name: /launch run/i }))

    await waitFor(() => expect(posted()).toBeDefined())
    expect(posted()?.body).toMatchObject({
      git_ref: "v2",
      snakemake_args: ["--until", "solve"],
      visibility: "public",
    })
  })

  it("rejects malformed environment variables before sending anything", async () => {
    setup()
    await userEvent.type(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
      "https://example.org/wf.git",
    )
    await userEvent.click(screen.getByText("Advanced"))
    await userEvent.type(screen.getByLabelText(/environment variables/i), "NOT_A_PAIR")
    await userEvent.click(screen.getByRole("button", { name: /launch run/i }))

    expect(toast.error).toHaveBeenCalledWith("Environment variables must be KEY=value lines")
    expect(posted()).toBeUndefined()
  })

  it("closes and opens the new run's tab once the launch succeeds", async () => {
    http.route("/api/v1/runs/", { id: "r7", status: "PENDING" })
    const { onOpenChange } = setup()
    await userEvent.type(
      screen.getByPlaceholderText("https://github.com/org/workflow.git"),
      "https://example.org/wf.git",
    )
    await userEvent.click(screen.getByRole("button", { name: /launch run/i }))

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    const open = useTabStore.getState().groups.flatMap((g) => g.entries.map((e) => e.key))
    expect(open.some((k) => k.includes("r7"))).toBe(true)
  })
})
