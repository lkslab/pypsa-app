/**
 * The workspace frame's three states, the chat filling the frame while the
 * editor is empty, the editor and the chat split once a tab is open, and the
 * editor alone when the chat is closed, off-screen, or the agent is disabled.
 */
import { act, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { EditorArea } from "@/components/shell/EditorArea"
import { keys } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { AuthProvider } from "@/stores/auth-provider"
import { EMPTY_CONTENTS, LIST_META, ME, VERSION, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { WorkspaceFrame, ChatToggle } from "./WorkspaceFrame"

let isMobile = false

vi.mock("@/hooks/use-mobile", () => ({
  useIsMobile: () => isMobile,
}))

vi.mock("@/components/ui/resizable", () => ({
  ResizablePanelGroup: ({ defaultLayout, children }: { defaultLayout?: unknown; children?: React.ReactNode }) => (
    <div data-testid="panel-group" data-default-layout={JSON.stringify(defaultLayout)}>
      {children}
    </div>
  ),
  ResizablePanel: ({
    id,
    defaultSize,
    minSize,
    maxSize,
    children,
  }: {
    id?: string
    defaultSize?: string
    minSize?: string
    maxSize?: string
    children?: React.ReactNode
  }) => (
    <div data-testid={id} data-default-size={defaultSize} data-min-size={minSize} data-max-size={maxSize}>
      {children}
    </div>
  ),
  ResizableHandle: ({ withHandle }: { withHandle?: boolean }) => (
    <div data-testid="resize-handle" data-with-handle={String(!!withHandle)} />
  ),
}))

let fetchStub: FetchStub

beforeEach(() => {
  isMobile = false
  fetchStub = stubFetch()
  fetchStub.route("/api/v1/projects/A", {
    id: "A",
    name: "Alpha",
    effective_role: "owner",
    instance_visible: false,
    is_personal: false,
    via_admin: false,
    path_missing: false,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  })
  fetchStub.route("/api/v1/projects/", { data: [], meta: { ...LIST_META, limit: 100 } })
  fetchStub.route("/api/v1/projects/A/contents", EMPTY_CONTENTS)
  fetchStub.route("/api/v1/projects/A/diff", { body: null }, 404)
  fetchStub.route("/api/v1/reports/", [])
  fetchStub.route("/api/v1/auth/me", ME)
  fetchStub.route("/api/v1/version/", { ...VERSION, agent: "ready" as const })
  useTabStore.setState({ projects: {}, activeProjectId: null })
  useTabStore.getState().setActiveProject("A")
  useWorkspaceLayout.setState({ sidebar: true, chat: true, sizes: {} })
})

/** Visible once auth has resolved with the agent ready, so absence checks can wait. */
function AgentProbe() {
  const { agent } = useAuth()
  return agent === "ready" ? <div data-testid="agent-on" /> : null
}

type AgentState = "unavailable" | "unconfigured" | "ready"

const renderFrame = ({
  chat = true,
  agent = "ready" as AgentState,
  path = "/projects/A",
  client = testQueryClient(),
}: { chat?: boolean; agent?: AgentState; path?: string; client?: QueryClient } = {}) => {
  fetchStub.route("/api/v1/version/", { ...VERSION, agent })
  const result = render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={client}>
        <AuthProvider>
          <AgentProbe />
          <WorkspaceFrame
            chat={chat ? ({ fill }) => <div data-testid="chat-pane" data-fill={String(fill)}>chat</div> : undefined}
          >
            <EditorArea />
          </WorkspaceFrame>
        </AuthProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
  return { ...result, client }
}

/** The frame plus a standalone header toggle beside it, as the shell composes them. */
const renderFrameWithToggle = ({ chat = true, agent = "ready" as AgentState, path = "/projects/A" } = {}) => {
  fetchStub.route("/api/v1/version/", { ...VERSION, agent })
  return render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={testQueryClient()}>
        <AuthProvider>
          <AgentProbe />
          <ChatToggle />
          <WorkspaceFrame
            chat={chat ? ({ fill }) => <div data-testid="chat-pane" data-fill={String(fill)}>chat</div> : undefined}
          >
            <EditorArea />
          </WorkspaceFrame>
        </AuthProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

const chat = () => screen.queryByTestId("chat-pane")
const openTab = () => useTabStore.getState().open({ kind: "network", networkId: "n1" })
const closeTab = () => useTabStore.getState().close("g1", "network:n1")

/** mod+B, with both modifiers set so the assertion holds on either platform. */
const press = (altKey = false) =>
  act(() => {
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "b", ctrlKey: true, metaKey: true, altKey }))
  })

describe("WorkspaceFrame", () => {
  it("fills the frame with the chat when no project is active at all", async () => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
    renderFrame()

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")
    expect(screen.queryByRole("tab")).not.toBeInTheDocument()
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()
  })

  it("fills the frame with the chat when the sole group is empty", async () => {
    const { client } = renderFrame()

    // Wait past the loading leg (which also fills, per useChatFill's docstring)
    // so this exercises the all-empty branch, not the loading one.
    await waitFor(() => expect(client.getQueryState(keys.projectContents("A"))?.status).toBe("success"))

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")
    expect(screen.queryByRole("tab")).not.toBeInTheDocument()
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()
  })

  it("renders the project overview split with the chat once a touched project's editor is empty", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [{ id: "n1", name: "Base case" }],
    })
    renderFrame()

    expect(await screen.findByRole("heading", { name: "Alpha" }, { timeout: 4000 })).toBeInTheDocument()
    expect(screen.getByTestId("chat-pane")).toHaveAttribute("data-fill", "false")
    expect(screen.getByTestId("resize-handle")).toBeInTheDocument()
  })

  it("renders the project overview alone once a touched project's editor is empty and the chat is closed", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [{ id: "n1", name: "Base case" }],
    })
    useWorkspaceLayout.setState({ chat: false })
    renderFrame()

    expect(await screen.findByRole("heading", { name: "Alpha" }, { timeout: 4000 })).toBeInTheDocument()
    expect(screen.queryByTestId("chat-pane")).not.toBeInTheDocument()
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()
  })

  it("splits the editor and the chat once a tab is open", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")

    act(() => openTab())

    expect(await screen.findByRole("tab")).toBeInTheDocument()
    expect(screen.getByTestId("resize-handle")).toBeInTheDocument()
    expect(screen.getByTestId("chat-pane")).toHaveAttribute("data-fill", "false")
  })

  it("fills the frame with the chat again once the last tab closes", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await screen.findByRole("tab")

    act(() => closeTab())

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()
  })

  it("mod+alt+B is a no-op while no tab is open, still toggles once one is, and mod+B never touches it", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")

    press(true)
    expect(chat()).toBeInTheDocument()
    expect(useWorkspaceLayout.getState().chat).toBe(true)

    act(() => openTab())
    await screen.findByRole("tab")

    press(true)
    expect(chat()).not.toBeInTheDocument()

    press(false)
    expect(chat()).not.toBeInTheDocument()
  })

  it("shows the chat with no tab open even when the store has it closed, and hides it once a tab opens", async () => {
    useWorkspaceLayout.setState({ chat: false })
    renderFrame()

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")

    act(() => openTab())
    await screen.findByRole("tab")

    expect(chat()).not.toBeInTheDocument()
    expect(useWorkspaceLayout.getState().chat).toBe(false)
  })

  it("shows the chat on mobile with no tab open and drops it once a tab opens", async () => {
    isMobile = true
    renderFrame()

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")

    act(() => openTab())
    await screen.findByRole("tab")

    expect(chat()).not.toBeInTheDocument()
  })

  it("gives the chat panel half the frame with no ceiling, and the editor a floor", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await screen.findByRole("tab")

    expect(screen.getByTestId("chat")).toHaveAttribute("data-default-size", "50%")
    expect(screen.getByTestId("chat")).not.toHaveAttribute("data-max-size")
    expect(screen.getByTestId("editor-area")).toHaveAttribute("data-min-size", "30%")
  })

  it("renders the handle without a grip", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await screen.findByRole("tab")

    expect(screen.getByTestId("resize-handle")).toHaveAttribute("data-with-handle", "false")
  })

  it("shows the empty editor placeholder outside a project route, whatever the store says", async () => {
    renderFrame({ chat: false, path: "/reports" })

    expect(await screen.findByText(/no editor open/i)).toBeInTheDocument()
    expect(chat()).not.toBeInTheDocument()

    act(() => openTab())
    await screen.findByRole("tab")
    expect(chat()).not.toBeInTheDocument()
  })

  it("shows the project overview instead of the empty editor placeholder on a project route with no chat callback", async () => {
    renderFrame({ chat: false })

    expect(await screen.findByRole("heading", { name: "Alpha" }, { timeout: 4000 })).toBeInTheDocument()
    expect(screen.queryByText(/no editor open/i)).not.toBeInTheDocument()
  })

  it("discards sizes persisted under the old surface key but keeps the new one", async () => {
    useWorkspaceLayout.setState({ sizes: { workspace: { sizes: [30, 70] } } })
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())

    expect(await screen.findByTestId("panel-group")).not.toHaveAttribute("data-default-layout")
  })

  it("carries sizes persisted under the new surface key", async () => {
    const layout = { sizes: [40, 60] }
    useWorkspaceLayout.setState({ sizes: { "workspace-split": layout } })
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())

    expect(await screen.findByTestId("panel-group")).toHaveAttribute("data-default-layout", JSON.stringify(layout))
  })

  it("re-reads the store on remount, so a freshly dragged width survives the last tab closing", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await screen.findByTestId("panel-group")

    const layout = { sizes: [35, 65] }
    act(() => useWorkspaceLayout.getState().setSizes("workspace-split", layout))
    act(() => closeTab())
    await screen.findByTestId("chat-pane")
    act(() => openTab())

    expect(await screen.findByTestId("panel-group")).toHaveAttribute("data-default-layout", JSON.stringify(layout))
  })
})

describe("ChatToggle", () => {
  it("chat toggle is not rendered below md", async () => {
    isMobile = true
    render(
      <MemoryRouter initialEntries={["/projects/A"]}>
        <QueryClientProvider client={testQueryClient()}>
          <AuthProvider>
            <AgentProbe />
            <ChatToggle />
          </AuthProvider>
        </QueryClientProvider>
      </MemoryRouter>,
    )
    await screen.findByTestId("agent-on")

    expect(screen.queryByRole("button", { name: /show chat/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /hide chat/i })).not.toBeInTheDocument()
  })

  it("renders even when the assistant is not configured yet", async () => {
    renderFrameWithToggle({ agent: "unconfigured" })
    await screen.findByTestId("chat-pane")

    expect(await screen.findByRole("button", { name: /hide chat/i })).toBeInTheDocument()
  })

  it("is pressed and disabled while the editor is empty, and a click leaves the chat in place", async () => {
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")

    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    expect(toggle).toHaveAttribute("aria-pressed", "true")
    expect(toggle).toHaveAttribute("aria-disabled", "true")

    await userEvent.click(toggle)
    expect(screen.getByTestId("chat-pane")).toBeInTheDocument()
    expect(useWorkspaceLayout.getState().chat).toBe(true)
  })

  it("is enabled once a touched project's contents load, even with the editor still empty", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      networks: [{ id: "n1", name: "Base case" }],
    })
    renderFrameWithToggle()

    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    await screen.findByRole("heading", { name: "Alpha" }, { timeout: 4000 })
    expect(toggle).not.toHaveAttribute("aria-disabled")
  })

  it("is enabled once a tab is open and a click hides the chat", async () => {
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await screen.findByRole("tab")

    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    expect(toggle).not.toHaveAttribute("aria-disabled")

    await userEvent.click(toggle)
    expect(screen.queryByTestId("chat-pane")).not.toBeInTheDocument()
  })

  it("shows the hint on hover while disabled", async () => {
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")

    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    await userEvent.hover(toggle)

    expect(await screen.findByText(/cannot be hidden while nothing else is open/i)).toBeInTheDocument()
  })
})
