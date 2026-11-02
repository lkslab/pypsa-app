/**
 * The no-session hero. It shows the Direction A layout (heading, composer, opener
 * chips, model label) with no sparkle, subline or footer, and it creates the
 * session on the first send, handing the id and the typed text back to the parent.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClientProvider } from "@tanstack/react-query"
import { MemoryRouter } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { createAgentSession, sendAgentMessage, showApiError, useCreateProject, useReport } from "@/lib/api/queries"
import { testQueryClient } from "@/test/query-harness"
import { useDialogStore } from "@/stores/dialogs"
import { peekChatDraft, sessionDraftKey } from "./drafts"
import { useActiveSessions } from "./sessions"
import { useTabStore, type TabEntry } from "@/workspace"
import { SUGGESTIONS } from "./suggestions"
import { NewChatComposer } from "./NewChatComposer"

let agentModels: string[] = ["model-a", "model-b"]
let canConfigureModels = false
let deploymentMode: "local" | "server" = "server"
let agent: "ready" | "unconfigured" = "ready"

vi.mock("@/stores/auth", () => ({
  useAuth: () => ({ agentModels, canConfigureModels, deploymentMode, agent }),
}))

const client = testQueryClient()

const renderComposer = (props: React.ComponentProps<typeof NewChatComposer>) =>
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <NewChatComposer {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  )

vi.mock("@/lib/api/queries", () => ({
  createAgentSession: vi.fn(),
  sendAgentMessage: vi.fn(),
  showApiError: vi.fn(),
  useReport: vi.fn(),
  useCreateProject: vi.fn(),
}))

const created = vi.mocked(createAgentSession)
const posted = vi.mocked(sendAgentMessage)
const errored = vi.mocked(showApiError)
const reportQuery = vi.mocked(useReport)
const createProjectQuery = vi.mocked(useCreateProject)

const PROJECT = "p1"
const NEW_PROJECT = "p9"
const REPORT_ID = "r1"

const session = { id: "s9", name: "New session", model: null, project_id: PROJECT }

/** Seeds a focused report tab, the same shape `ReportTab.test.tsx` seeds. */
function focusReportTab(reportId: string) {
  const entry: TabEntry = { key: `report:${reportId}`, desc: { kind: "report", reportId, projectId: PROJECT }, state: { fields: {}, scratch: {} } }
  useTabStore.setState({
    activeProjectId: PROJECT,
    projects: {
      [PROJECT]: { groups: [{ id: "g1", entries: [entry], activeKey: entry.key }], focusedGroupId: "g1" },
    },
  })
}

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
  posted.mockResolvedValue(undefined as never)
  useActiveSessions.setState({ activeSessions: {} })
  reportQuery.mockReturnValue({ data: undefined } as never)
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
    for (const s of SUGGESTIONS) expect(screen.getByRole("button", { name: s })).toBeTruthy()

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

    await waitFor(() => expect(created).toHaveBeenCalledWith(expect.anything(), PROJECT, null))
    expect(onStarted).toHaveBeenCalledWith(PROJECT)
    expect(createProjectMutateAsync).not.toHaveBeenCalled()
    expect(created.mock.invocationCallOrder[0]).toBeLessThan(posted.mock.invocationCallOrder[0])
    expect(posted).toHaveBeenCalledWith("s9", { content: "First question", skill: null })
    expect(useActiveSessions.getState().activeSessions[PROJECT]).toBe("s9")
    expect(posted.mock.invocationCallOrder[0]).toBeLessThan(onStarted.mock.invocationCallOrder[0])
  })

  it("toasts a rejected post, still opens the session and keeps the text as its draft", async () => {
    posted.mockRejectedValueOnce(new Error("boom"))
    const onStarted = vi.fn()
    renderComposer({ projectId: PROJECT, onStarted })

    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Lost text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(PROJECT))
    expect(errored).toHaveBeenCalled()
    expect(useActiveSessions.getState().activeSessions[PROJECT]).toBe("s9")
    expect(peekChatDraft(sessionDraftKey("s9"))).toBe("Lost text")
  })

  it("passes a non-default model chosen before the first message", async () => {
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    await userEvent.click(screen.getByRole("button", { name: "model-a" }))
    await userEvent.click(await screen.findByRole("option", { name: /model-b/ }))

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(created).toHaveBeenCalledWith(expect.anything(), PROJECT, "model-b"))
  })

  it("hands an armed skill back with the first message, even with no text", async () => {
    const onStarted = vi.fn()
    renderComposer({ projectId: PROJECT, onStarted })
    await userEvent.click(screen.getByRole("button", { name: "Study" }))
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(onStarted).toHaveBeenCalledWith(PROJECT),
    )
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
    expect(posted).not.toHaveBeenCalled()
    expect(useActiveSessions.getState().activeSessions[PROJECT]).toBeUndefined()
    expect(box).toHaveValue("Kept text")
  })

  it("fills the composer from an opener chip without sending", async () => {
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    await userEvent.click(screen.getByRole("button", { name: SUGGESTIONS[0] }))

    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue(SUGGESTIONS[0])
    expect(created).not.toHaveBeenCalled()
  })

  it("shows a chip naming the focused report and sends its id on create", async () => {
    focusReportTab(REPORT_ID)
    reportQuery.mockReturnValue({ data: { name: "Q3 Overview" } } as never)
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.getByText("Q3 Overview")).toBeTruthy()

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(created).toHaveBeenCalledWith(expect.anything(), PROJECT, null, REPORT_ID))
  })

  it("dismissing the chip creates the session without a report id", async () => {
    focusReportTab(REPORT_ID)
    reportQuery.mockReturnValue({ data: { name: "Q3 Overview" } } as never)
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    await userEvent.click(screen.getByRole("button", { name: /unbind report/i }))
    expect(screen.queryByText("Q3 Overview")).toBeNull()

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(created).toHaveBeenCalledWith(expect.anything(), PROJECT, null))
  })

  it("shows no chip and sends no report id when no report tab is focused", () => {
    renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.queryByRole("button", { name: /unbind report/i })).toBeNull()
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
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <NewChatComposer key="dp-b" projectId="dp-b" onStarted={onStarted} />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("")

    view.rerender(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <NewChatComposer key="dp-a" projectId="dp-a" onStarted={onStarted} />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("For project A")
  })

  it("keeps an opener chip pick as a draft", async () => {
    const view = renderComposer({ projectId: "dp-chip", onStarted: vi.fn() })
    await userEvent.click(screen.getByRole("button", { name: SUGGESTIONS[0] }))
    view.unmount()

    renderComposer({ projectId: "dp-chip", onStarted: vi.fn() })
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue(SUGGESTIONS[0])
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
    await waitFor(() => expect(created).toHaveBeenCalledWith(expect.anything(), NEW_PROJECT, null))
    expect(onStarted).toHaveBeenCalledWith(NEW_PROJECT)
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

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(NEW_PROJECT))
    expect(createProjectMutateAsync).toHaveBeenCalledTimes(1)
    expect(created).toHaveBeenNthCalledWith(2, expect.anything(), NEW_PROJECT, null)
  })
})
