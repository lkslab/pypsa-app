/**
 * The no-session hero. It shows the Direction A layout (heading, composer,
 * study-type tiles, model label) with no sparkle, subline or footer, and it
 * creates the session on the first send, handing the id and the typed text back
 * to the parent, with the picked tile named on the session when one was.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { createAgentSession, showApiError, useCreateProject } from "@/lib/api/queries"
import { useDialogStore } from "@/stores/dialogs"
import { useTabStore } from "@/stores/tabs"
import { NewChatComposer } from "./NewChatComposer"
import { STUDY_TYPES } from "./study-types"

let agentModels: string[] = ["model-a", "model-b"]
let canConfigureModels = false
let deploymentMode: "local" | "server" = "server"
let agent: "ready" | "unconfigured" = "ready"

vi.mock("@/stores/auth", () => ({
  useAuth: () => ({ agentModels, canConfigureModels, deploymentMode, agent }),
}))

const renderComposer = (props: React.ComponentProps<typeof NewChatComposer>) =>
  render(
    <MemoryRouter>
      <NewChatComposer {...props} />
    </MemoryRouter>,
  )

vi.mock("@/lib/api/queries", () => ({
  createAgentSession: vi.fn(),
  showApiError: vi.fn(),
  useCreateProject: vi.fn(),
}))

const created = vi.mocked(createAgentSession)
const errored = vi.mocked(showApiError)
const createProjectQuery = vi.mocked(useCreateProject)

const PROJECT = "p1"
const NEW_PROJECT = "p9"

const session = { id: "s9", name: "New session", model: null, project_id: PROJECT }

/** No composer test drives the project-create mutation's own pending/error
 *  state through anything but `mutateAsync`, so only that is stubbed. */
const createProjectMutateAsync = vi.fn()

beforeEach(() => {
  useDialogStore.setState({ open: null })
  agentModels = ["model-a", "model-b"]
  canConfigureModels = false
  deploymentMode = "server"
  agent = "ready"
  created.mockResolvedValue(session as never)
  createProjectMutateAsync.mockReset().mockResolvedValue({ id: NEW_PROJECT })
  createProjectQuery.mockReturnValue({ mutateAsync: createProjectMutateAsync } as never)
})

afterEach(() => {
  vi.clearAllMocks()
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

describe("NewChatComposer", () => {
  it("renders the Direction A hero with no sparkle, subline or footer", () => {
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.getByRole("heading", { name: "Where would you like to start?" })).toBeTruthy()
    expect(screen.getByPlaceholderText(/ask/i)).toBeTruthy()
    for (const t of STUDY_TYPES) {
      expect(screen.getByRole("button", { name: t.label })).toBeTruthy()
    }

    expect(
      screen.queryByText("Ask about this project's networks, or have a report written."),
    ).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
    expect(document.querySelector(".lucide-sparkles")).toBeNull()
  })

  it("disables the composer with no working model and links an admin to the settings", () => {
    agent = "unconfigured"
    canConfigureModels = true
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.getByPlaceholderText("No working model yet")).toBeDisabled()
    expect(screen.getByRole("link", { name: "Manage models" })).toHaveAttribute("href", "/admin/models")
  })

  it("points a local-mode user to Settings, and anyone else to an admin", async () => {
    agent = "unconfigured"
    deploymentMode = "local"
    canConfigureModels = true
    const { unmount } = renderComposer({ projectId: PROJECT, onStarted: vi.fn() })
    expect(screen.queryByRole("link", { name: "Manage models" })).toBeNull()
    await userEvent.click(screen.getByRole("button", { name: "Manage models" }))
    expect(useDialogStore.getState().open).toEqual({ kind: "settings", section: "assistant-model" })
    unmount()

    deploymentMode = "server"
    canConfigureModels = false
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })
    expect(screen.getByText("Ask an admin to enable a model")).toBeTruthy()
    expect(screen.queryByRole("link", { name: "Manage models" })).toBeNull()
  })

  it("shows the default model as a plain label when only one is configured", () => {
    agentModels = ["only-model"]
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.getByText("only-model")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "only-model" })).toBeNull()
  })

  it("creates a default-model session and hands back the id and text on send", async () => {
    const onStarted = vi.fn()
    renderComposer({ projectId: PROJECT, onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "First question")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(created).toHaveBeenCalledWith(PROJECT, null, null))
    expect(onStarted).toHaveBeenCalledWith("s9", { content: "First question" }, PROJECT)
    expect(createProjectMutateAsync).not.toHaveBeenCalled()
  })

  it("passes a non-default model chosen before the first message", async () => {
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    await userEvent.click(screen.getByRole("button", { name: "model-a" }))
    await userEvent.click(await screen.findByRole("option", { name: /model-b/ }))

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(created).toHaveBeenCalledWith(PROJECT, "model-b", null))
  })

  it("keeps the text and skips onStarted when the create fails", async () => {
    created.mockRejectedValueOnce(new Error("boom"))
    const onStarted = vi.fn()
    renderComposer({ projectId: PROJECT, onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(errored).toHaveBeenCalled())
    expect(onStarted).not.toHaveBeenCalled()
    expect(box).toHaveValue("Kept text")
  })

  it("a tile marks itself picked, writes nothing into the composer, and names the session's study type", async () => {
    const onStarted = vi.fn()
    renderComposer({ projectId: PROJECT, onStarted })
    const box = screen.getByPlaceholderText(/ask/i)
    // The draft store outlives a test: start from an empty box.
    await userEvent.clear(box)

    await userEvent.click(screen.getByRole("button", { name: "Capacity expansion" }))

    expect(box).toHaveValue("")
    expect(box).toHaveFocus()
    expect(screen.getByRole("button", { name: "Capacity expansion" })).toHaveAttribute("aria-pressed", "true")
    // A tile alone starts nothing, the reader still sends the first message.
    expect(created).not.toHaveBeenCalled()

    await userEvent.type(box, "For Spain.")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(created).toHaveBeenCalledWith(PROJECT, null, "capacity-expansion"))
    expect(onStarted).toHaveBeenCalledWith("s9", { content: "For Spain." }, PROJECT)
  })

  it("a second tile replaces the first, and the picked tile clicked again clears the pick", async () => {
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })
    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.clear(box)
    await userEvent.type(box, "For Spain.")

    await userEvent.click(screen.getByRole("button", { name: "Storage dispatch" }))
    await userEvent.click(screen.getByRole("button", { name: "Municipal heat" }))
    expect(screen.getAllByRole("button", { pressed: true }).map((b) => b.textContent)).toEqual(["Municipal heat"])
    expect(box).toHaveValue("For Spain.")

    await userEvent.click(screen.getByRole("button", { name: "Municipal heat" }))
    expect(screen.queryAllByRole("button", { pressed: true })).toHaveLength(0)

    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(created).toHaveBeenCalledWith(PROJECT, null, null))
  })

  it("shows the Manage models… footer only when canConfigureModels", async () => {
    canConfigureModels = true
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    await userEvent.click(screen.getByRole("button", { name: "model-a" }))
    expect(await screen.findByRole("link", { name: "Manage models…" })).toHaveAttribute(
      "href",
      "/admin/models",
    )
  })
})

describe("NewChatComposer draft stash", () => {
  // The stash is module-level, so each test owns its project ids.
  it("keeps a draft per project across a switch and back", async () => {
    const onStarted = vi.fn()
    const view = renderComposer({ projectId: "dp-a", onStarted })
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "For project A")

    view.rerender(
      <MemoryRouter>
        <NewChatComposer key="dp-b" projectId="dp-b" onStarted={onStarted} />
      </MemoryRouter>,
    )
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("")

    view.rerender(
      <MemoryRouter>
        <NewChatComposer key="dp-a" projectId="dp-a" onStarted={onStarted} />
      </MemoryRouter>,
    )
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("For project A")
  })

  it("clears the draft once the session is created", async () => {
    const view = renderComposer({ projectId: "dp-sent", onStarted: vi.fn() })
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Goes out")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(created).toHaveBeenCalled())
    view.unmount()

    renderComposer({ projectId: "dp-sent", onStarted: vi.fn() })
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("")
  })

  it("keeps the draft when the create fails", async () => {
    created.mockRejectedValueOnce(new Error("boom"))
    const view = renderComposer({ projectId: "dp-fail", onStarted: vi.fn() })
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Retry me")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(errored).toHaveBeenCalled())
    view.unmount()

    renderComposer({ projectId: "dp-fail", onStarted: vi.fn() })
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("Retry me")
  })
})

/** The zero-projects landing composer: no `projectId` prop at all. */
describe("NewChatComposer with no project yet", () => {
  it("creates a project before the session, and hands its id back on start", async () => {
    const onStarted = vi.fn()
    renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "First question")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(createProjectMutateAsync).toHaveBeenCalledWith({}))
    await waitFor(() => expect(created).toHaveBeenCalledWith(NEW_PROJECT, null, null))
    expect(onStarted).toHaveBeenCalledWith("s9", { content: "First question" }, NEW_PROJECT)
  })

  it("reports a failed project create without also trying to create a session", async () => {
    createProjectMutateAsync.mockRejectedValueOnce(new Error("boom"))
    const onStarted = vi.fn()
    renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    // The project-create mutation's own onError already reports this failure,
    // so the composer itself must not report it a second time.
    await waitFor(() => expect(box).toBeEnabled())
    expect(created).not.toHaveBeenCalled()
    expect(errored).not.toHaveBeenCalled()
    expect(onStarted).not.toHaveBeenCalled()
    expect(box).toHaveValue("Kept text")
  })

  it("reports a failed session create once the project it just made exists", async () => {
    created.mockRejectedValueOnce(new Error("boom"))
    const onStarted = vi.fn()
    renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(errored).toHaveBeenCalled())
    expect(onStarted).not.toHaveBeenCalled()
    expect(box).toHaveValue("Kept text")
  })

  it("retries the session create after a failure without making a second project", async () => {
    created.mockRejectedValueOnce(new Error("boom"))
    const onStarted = vi.fn()
    renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(errored).toHaveBeenCalled())

    // The retry reuses the project the first attempt already made.
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith("s9", { content: "Kept text" }, NEW_PROJECT))
    expect(createProjectMutateAsync).toHaveBeenCalledTimes(1)
    expect(created).toHaveBeenNthCalledWith(2, NEW_PROJECT, null, null)
  })
})
