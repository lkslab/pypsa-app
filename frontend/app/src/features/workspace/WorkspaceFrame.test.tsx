/**
 * The workspace frame's two columns, the editor and the chat. Which of them are
 * on screen is the layout store's answer, with one exception. A deployment with
 * the agent off hands the frame no chat, and no stored flag can conjure one back.
 */
import { act, render, screen } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { EditorArea } from "@/components/shell/EditorArea"
import { AuthProvider, useAuth } from "@/stores/auth"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { WorkspaceFrame, ChatToggle } from "./WorkspaceFrame"

let isMobile = false

vi.mock("@/hooks/use-mobile", () => ({
  useIsMobile: () => isMobile,
}))

let fetchStub: FetchStub

beforeEach(() => {
  isMobile = false
  fetchStub = stubFetch()
  fetchStub.route("/api/v1/projects/A", { id: "A", name: "Alpha" })
  fetchStub.route("/api/v1/projects/", { data: [], meta: { total: 0, offset: 0, limit: 100, count: 0 } })
  fetchStub.route("/api/v1/projects/A/contents", { networks: [], reports: [], runs: [] })
  fetchStub.route("/api/v1/auth/me", { id: "u1", username: "alice", role: "user", permissions: [] })
  fetchStub.route("/api/v1/version/", {
    version: "1.0.0",
    mode: "server",
    auth_enabled: true,
    runs_enabled: false,
    agent_enabled: true,
  })
  useTabStore.setState({ projects: {}, activeProjectId: null })
  useTabStore.getState().setActiveProject("A")
  useWorkspaceLayout.setState({ sidebar: true, chat: true, sizes: {} })
})

/** Visible once auth has resolved with the agent on, so absence checks can wait. */
function AgentProbe() {
  const { agentEnabled } = useAuth()
  return agentEnabled ? <div data-testid="agent-on" /> : null
}

const renderFrame = ({ chat = true, agentEnabled = true } = {}) => {
  fetchStub.route("/api/v1/version/", {
    version: "1.0.0",
    mode: "server",
    auth_enabled: true,
    runs_enabled: false,
    agent_enabled: agentEnabled,
  })
  return render(
    <MemoryRouter initialEntries={["/projects/A"]}>
      <QueryClientProvider client={testQueryClient()}>
        <AuthProvider>
          <AgentProbe />
          <WorkspaceFrame chat={chat ? <div data-testid="chat-pane">chat</div> : undefined}>
            <EditorArea />
          </WorkspaceFrame>
        </AuthProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

const chat = () => screen.queryByTestId("chat-pane")

/** mod+B, with both modifiers set so the assertion holds on either platform. */
const press = (altKey = false) =>
  act(() => {
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "b", ctrlKey: true, metaKey: true, altKey }))
  })

describe("WorkspaceFrame", () => {
  it("shows the editor and the chat, and no explorer of its own", async () => {
    renderFrame()

    expect(await screen.findByText(/no editor open/i)).toBeInTheDocument()
    expect(chat()).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /hide explorer/i })).not.toBeInTheDocument()
  })

  it("drops the chat column when the store closes it, offering no toggle of its own", async () => {
    renderFrame()
    await screen.findByText(/no editor open/i)
    await screen.findByTestId("agent-on")

    act(() => useWorkspaceLayout.getState().toggle("chat"))
    expect(chat()).not.toBeInTheDocument()
    // The one toggle lives in the shell header, outside this frame.
    expect(screen.queryByRole("button", { name: /show chat/i })).not.toBeInTheDocument()
  })

  it("keeps the chat toggle out of sight everywhere when the agent is off", async () => {
    renderFrame({ agentEnabled: false })
    await screen.findByText(/no editor open/i)

    act(() => useWorkspaceLayout.getState().toggle("chat"))
    expect(screen.queryByRole("button", { name: /show chat/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /hide chat/i })).not.toBeInTheDocument()
  })

  it("keeps chat toggles out of the tab strips, closed chat and split view included", async () => {
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            { id: "g1", entries: [], activeKey: null },
            { id: "g2", entries: [], activeKey: null },
          ],
          focusedGroupId: "g1",
        },
      },
      activeProjectId: "A",
    })
    renderFrame()
    await screen.findAllByText(/no editor open/i)
    await screen.findByTestId("agent-on")

    act(() => useWorkspaceLayout.getState().toggle("chat"))
    expect(screen.queryByRole("button", { name: /show chat/i })).not.toBeInTheDocument()
  })

  it("renders no chat column without a chat to render, whatever the store says", async () => {
    renderFrame({ chat: false })
    await screen.findByText(/no editor open/i)

    expect(useWorkspaceLayout.getState().chat).toBe(true)
    expect(chat()).not.toBeInTheDocument()
  })

  it("shows the empty editor with no groups at all, the chat still beside it", async () => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
    renderFrame()

    expect(await screen.findByText(/no editor open/i)).toBeInTheDocument()
    expect(chat()).toBeInTheDocument()
  })

  it("toggles the chat on mod+alt+B and leaves it untouched on mod+B", async () => {
    renderFrame()
    await screen.findByText(/no editor open/i)

    press()
    expect(chat()).toBeInTheDocument()

    press(true)
    expect(chat()).not.toBeInTheDocument()
  })

  it("chat column is absent below md even when the store says open", async () => {
    isMobile = true
    renderFrame()
    await screen.findByText(/no editor open/i)

    expect(chat()).not.toBeInTheDocument()
    expect(useWorkspaceLayout.getState().chat).toBe(true)
  })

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
})
