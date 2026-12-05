/**
 * The workspace frame's states, the chat filling the frame while the editor
 * has no open tab, the editor and the chat split once a tab is open, and the
 * editor alone when the chat is closed or the agent is disabled. On mobile
 * there is never a split. The header toggle swaps the whole frame between the
 * editor and the full-frame chat, opening a tab brings the editor forward, and
 * the persisted desktop chat preference is never read or written.
 */
import { useState } from "react"
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { EditorArea } from "./EditorArea"
import { useAuth } from "@/stores/auth"
import {
  editorTabStrip,
  EMPTY_CONTENTS,
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  NETWORK_ENTRY,
  LIST_META,
  PROJECT,
  renderApp,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { openTab as openTabDoor } from "./actions"
import { DEFAULT_FRAME, type FrameState } from "./frame"
import { useTabStore } from "./store"

const setFrame = (patch: Partial<FrameState>) =>
  useTabStore.setState((s) => ({ frame: { ...s.frame, ...patch } }))
import { ChatToggle } from "./ChatToggle"
import { WorkspaceFrame } from "./WorkspaceFrame"

// A store, so a test can flip the breakpoint and re-render the frame.
const mobileFlag = vi.hoisted(() => {
  let value = false
  const listeners = new Set<() => void>()
  return {
    get: () => value,
    set: (v: boolean) => {
      value = v
      listeners.forEach((l) => l())
    },
    subscribe: (l: () => void) => {
      listeners.add(l)
      return () => listeners.delete(l)
    },
  }
})

vi.mock("@/hooks/use-mobile", async () => {
  const { useSyncExternalStore } = await import("react")
  return {
    useIsMobile: () => useSyncExternalStore(mobileFlag.subscribe, mobileFlag.get),
    isMobileViewport: () => mobileFlag.get(),
  }
})

const setMobile = (v: boolean) => act(() => mobileFlag.set(v))

let onLayoutChanged: ((l: Record<string, number>) => void) | undefined

vi.mock("@/components/ui/resizable", () => ({
  ResizablePanelGroup: ({
    defaultLayout,
    onLayoutChanged: onChanged,
    children,
  }: {
    defaultLayout?: unknown
    onLayoutChanged?: (l: Record<string, number>) => void
    children?: React.ReactNode
  }) => {
    onLayoutChanged = onChanged
    return (
      <div data-testid="panel-group" data-default-layout={JSON.stringify(defaultLayout)}>
        {children}
      </div>
    )
  },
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
    <div
      data-testid={id}
      data-default-size={defaultSize}
      data-min-size={minSize}
      data-max-size={maxSize}
    >
      {children}
    </div>
  ),
  ResizableHandle: ({ withHandle }: { withHandle?: boolean }) => (
    <div data-testid="resize-handle" data-with-handle={String(!!withHandle)} />
  ),
}))

let fetchStub: FetchStub

beforeEach(() => {
  mobileFlag.set(false)
  onLayoutChanged = undefined
  fetchStub = stubFetch()
  routeProject(fetchStub, { ...PROJECT, id: "A", name: "Alpha", effective_role: "owner" })
  fetchStub.route("/api/v1/projects/", { data: [], meta: { ...LIST_META, limit: 100 } })
  fetchStub.route("/api/v1/reports/", [])
  // The network tabs the tests open mount the real network pane.
  fetchStub.route("/api/v1/projects/A/networks/detail", {
    ...NETWORK_ENTRY,
    effective_role: "owner",
  })
  fetchStub.route("/api/v1/projects/A/networks/map", EMPTY_MAP_GEO)
  fetchStub.route("/api/v1/projects/A/networks/map/sources", EMPTY_MAP_SOURCES)
  // A network tab opens on Results: an empty board for it to read.
  fetchStub.route("/api/v1/projects/A/boards/network", {
    scope_kind: "network",
    scope_id: NETWORK_ENTRY.path,
    name: NETWORK_ENTRY.name,
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
  })
  fetchStub.route("/api/v1/projects/A/networks/components/Carrier", {
    columns: [],
    attributes: {},
    component: "Carrier",
    data: [],
    dtypes: {},
    index: [],
    limit: 50,
    offset: 0,
    total: 0,
  })
  useTabStore.setState({ projects: {}, activeProjectId: null, frame: { ...DEFAULT_FRAME } })
  useTabStore.getState().setActiveProject("A")
})

/** A chat with state of its own, standing in for the draft a remount would lose. */
function ChatStub({ fill }: { fill: boolean }) {
  const [draft, setDraft] = useState("")
  return (
    <div data-testid="chat-pane" data-fill={String(fill)}>
      <input aria-label="draft" value={draft} onChange={(e) => setDraft(e.target.value)} />
    </div>
  )
}

/** Visible once auth has resolved with the agent ready, so absence checks can wait. */
function AgentProbe() {
  const { agent } = useAuth()
  return agent === "ready" ? <div data-testid="agent-on" /> : null
}

type AgentState = "unconfigured" | "ready"

const renderFrame = ({
  chat = true,
  agent = "ready" as AgentState,
  path = "/projects/A",
}: { chat?: boolean; agent?: AgentState; path?: string } = {}) =>
  renderApp(
    <>
      <AgentProbe />
      <WorkspaceFrame chat={chat ? ({ fill }) => <ChatStub fill={fill} /> : undefined}>
        <EditorArea />
      </WorkspaceFrame>
    </>,
    { route: path, stub: fetchStub, auth: { version: { agent } } },
  )

/** The frame as the shell composes it. */
const renderFrameWithToggle = ({
  chat = true,
  agent = "ready" as AgentState,
  path = "/projects/A",
} = {}) =>
  renderApp(
    <>
      <AgentProbe />
      {mobileFlag.get() && <ChatToggle />}
      <WorkspaceFrame chat={chat ? ({ fill }) => <ChatStub fill={fill} /> : undefined}>
        <EditorArea />
      </WorkspaceFrame>
    </>,
    { route: path, stub: fetchStub, auth: { version: { agent } } },
  )

const chat = () => screen.queryByTestId("chat-pane")
/** The chat's DOM node, in the document whether or not it is showing. */
const draftBox = () => screen.getByLabelText("draft") as HTMLInputElement
const openTab = () => useTabStore.getState().open({ kind: "network", path: "n1", projectId: "A" })
const openSecondTab = () => openTabDoor({ kind: "network", path: "n2", projectId: "A" })
const closeTab = () => useTabStore.getState().close("g1", "network:n1")
/** mod+B, with both modifiers set so the assertion holds on either platform. */
const press = (altKey = false) =>
  act(() => {
    window.dispatchEvent(
      new KeyboardEvent("keydown", { key: "b", ctrlKey: true, metaKey: true, altKey }),
    )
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
    renderFrame()

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")
    expect(screen.queryByRole("tab")).not.toBeInTheDocument()
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()
  })

  it("fills the frame with the chat for a project with content but no open tab", async () => {
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      sessions: [
        {
          id: "s1",
          name: "First chat",
          model: null,
          project_id: "A",
          updated_at: "2026-01-01T00:00:00Z",
        },
      ],
    })
    renderFrame()

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")
    expect(screen.queryByRole("tab")).not.toBeInTheDocument()
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()
  })

  it("splits the editor and the chat once a tab is open", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")

    act(() => openTab())

    expect(await within(editorTabStrip()).findByRole("tab")).toBeInTheDocument()
    expect(screen.getByTestId("resize-handle")).toBeInTheDocument()
    expect(screen.getByTestId("chat-pane")).toHaveAttribute("data-fill", "false")
  })

  it("fills the frame with the chat again once the last tab closes", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    act(() => closeTab())

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()
  })

  it("mod+alt+B is a no-op while no tab is open, still toggles once one is, and mod+B never touches it", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")

    press(true)
    expect(chat()).toBeInTheDocument()
    expect(useTabStore.getState().frame.chat).toBe(true)

    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    press(true)
    expect(chat()).not.toBeVisible()

    press(false)
    expect(chat()).not.toBeVisible()
  })

  it("shows the chat with no tab open even when the store has it closed, and hides it once a tab opens", async () => {
    setFrame({ chat: false })
    renderFrame()

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")

    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    expect(chat()).not.toBeVisible()
    expect(useTabStore.getState().frame.chat).toBe(false)
  })

  it("returns to the filling chat once the last tab closes, even with the store's chat closed", async () => {
    setFrame({ chat: false })
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")
    expect(chat()).not.toBeVisible()

    act(() => closeTab())

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")
    expect(useTabStore.getState().frame.chat).toBe(false)
  })

  it("gives the chat panel half the frame with no ceiling, and the editor a floor", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    expect(screen.getByTestId("chat")).toHaveAttribute("data-default-size", "50%")
    expect(screen.getByTestId("chat")).not.toHaveAttribute("data-max-size")
    expect(screen.getByTestId("editor-area")).toHaveAttribute("data-min-size", "30%")
  })

  it("renders the handle without a grip", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    expect(screen.getByTestId("resize-handle")).toHaveAttribute("data-with-handle", "false")
  })

  it("shows the empty editor placeholder outside a project route, whatever the store says", async () => {
    renderFrame({ chat: false, path: "/reports" })

    expect(await screen.findByText(/no editor open/i)).toBeInTheDocument()
    expect(chat()).not.toBeInTheDocument()

    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")
    expect(chat()).not.toBeInTheDocument()
  })

  it("shows the empty editor placeholder on a project route with no chat callback", async () => {
    renderFrame({ chat: false })

    expect(await screen.findByText(/no editor open/i)).toBeInTheDocument()
  })

  it("discards sizes persisted under the old surface key but keeps the new one", async () => {
    setFrame({ sizes: { workspace: { sizes: [30, 70] } } })
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())

    expect(await screen.findByTestId("panel-group")).not.toHaveAttribute("data-default-layout")
  })

  it("carries sizes persisted under the new surface key", async () => {
    const layout = { sizes: [40, 60] }
    setFrame({ sizes: { "workspace-split": layout } })
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())

    expect(await screen.findByTestId("panel-group")).toHaveAttribute(
      "data-default-layout",
      JSON.stringify(layout),
    )
  })
})

describe("layout changes keep the chat mounted", () => {
  /** Type a draft and return the node holding it, to compare after a layout change. */
  const typeDraft = async () => {
    const box = draftBox()
    await userEvent.type(box, "half-typed")
    return box
  }
  const expectKept = (box: HTMLInputElement) => {
    expect(draftBox()).toBe(box)
    expect(box).toHaveValue("half-typed")
  }

  it("survives the desktop chat toggle closing and reopening", async () => {
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")
    const box = await typeDraft()

    await userEvent.click(screen.getByRole("button", { name: /hide chat/i }))
    expect(chat()).not.toBeVisible()
    expectKept(box)

    await userEvent.click(screen.getByRole("button", { name: /show chat/i }))
    expect(chat()).toBeVisible()
    expectKept(box)
  })

  it("survives the first tab opening and the last one closing", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    const box = await typeDraft()

    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")
    expectKept(box)

    act(() => closeTab())
    await waitFor(() => expect(chat()).toHaveAttribute("data-fill", "true"))
    expectKept(box)
  })

  it("survives the mobile chat and editor swap both ways", async () => {
    mobileFlag.set(true)
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")
    const box = await typeDraft()

    await userEvent.click(screen.getByRole("button", { name: /show chat/i }))
    expect(chat()).toBeVisible()
    expectKept(box)

    await userEvent.click(screen.getByRole("button", { name: /hide chat/i }))
    expect(chat()).not.toBeVisible()
    expectKept(box)
  })

  it("survives the breakpoint flipping to mobile and back", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")
    const box = await typeDraft()

    setMobile(true)
    expect(chat()).not.toBeVisible()
    expectKept(box)

    setMobile(false)
    expect(chat()).toBeVisible()
    expectKept(box)
  })

  it("keeps a hidden chat in the document, out of sight", async () => {
    setFrame({ chat: false })
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    expect(chat()).toBeInTheDocument()
    expect(chat()).not.toBeVisible()
  })

  it("persists a split layout but never a lone panel's", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    const split = { "editor-area": 40, chat: 60 }
    act(() => onLayoutChanged?.(split))
    expect(useTabStore.getState().frame.sizes["workspace-split"]).toEqual(split)

    act(() => onLayoutChanged?.({ "editor-area": 100 }))
    act(() => onLayoutChanged?.({ chat: 100 }))
    expect(useTabStore.getState().frame.sizes["workspace-split"]).toEqual(split)
  })
})

describe("trailing chat toggle", () => {
  const strips = () => Array.from(document.querySelectorAll<HTMLElement>("[data-tabstrip]"))
  const split = async () => {
    act(() => openTab())
    act(() => useTabStore.getState().splitRight("g1", "network:n1"))
    await waitFor(() => expect(strips()).toHaveLength(2))
  }

  it("sits in the right strip only, outside the tablist and not a tab", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    await split()

    const [left, right] = strips()
    expect(within(left).queryByRole("button", { name: /(hide|show) chat/i })).toBeNull()
    const toggle = within(right).getByRole("button", { name: /(hide|show) chat/i })
    expect(screen.getAllByRole("button", { name: /(hide|show) chat/i })).toHaveLength(1)
    expect(within(right).getByRole("tablist")).not.toContainElement(toggle)
    expect(toggle.closest("[role=tab]")).toBeNull()
    expect(toggle.parentElement).toHaveClass("ml-auto")
  })

  it("is absent from the strips on mobile", async () => {
    mobileFlag.set(true)
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await waitFor(() => expect(strips()).toHaveLength(1))
    expect(within(strips()[0]).queryByRole("button", { name: /(hide|show) chat/i })).toBeNull()
  })
})

describe("ChatToggle", () => {
  it("is absent on desktop while the chat fills the frame, there is no strip", async () => {
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")
    expect(screen.queryByRole("button", { name: /(hide|show) chat/i })).not.toBeInTheDocument()
  })

  it("renders even when the assistant is not configured yet", async () => {
    mobileFlag.set(true)
    renderFrameWithToggle({ agent: "unconfigured" })
    await screen.findByTestId("chat-pane")

    expect(await screen.findByRole("button", { name: /hide chat/i })).toBeInTheDocument()
  })

  it("is pressed and disabled while the editor is empty, and a click leaves the chat in place", async () => {
    mobileFlag.set(true)
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")

    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    expect(toggle).toHaveAttribute("aria-pressed", "true")
    expect(toggle).toHaveAttribute("aria-disabled", "true")

    await userEvent.click(toggle)
    expect(screen.getByTestId("chat-pane")).toBeInTheDocument()
    expect(useTabStore.getState().frame.chat).toBe(true)
  })

  it("stays disabled for a project with content while no tab is open", async () => {
    mobileFlag.set(true)
    fetchStub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
    })
    renderFrameWithToggle()

    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    expect(toggle).toHaveAttribute("aria-disabled", "true")
  })

  it("is enabled once a tab is open and a click hides the chat", async () => {
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    expect(toggle).not.toHaveAttribute("aria-disabled")

    await userEvent.click(toggle)
    expect(screen.getByTestId("chat-pane")).not.toBeVisible()
  })

  it("shows the hint on hover while disabled", async () => {
    mobileFlag.set(true)
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")

    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    await userEvent.hover(toggle)

    expect(
      await screen.findByText(/cannot be hidden while nothing else is open/i),
    ).toBeInTheDocument()
  })
})

describe("on mobile", () => {
  beforeEach(() => {
    mobileFlag.set(true)
  })

  /** The selected tab's index in the strip, the identity the swap must preserve. */
  const selectedTabIndex = () =>
    within(editorTabStrip())
      .getAllByRole("tab")
      .findIndex((t) => t.getAttribute("aria-selected") === "true")

  it("fills the frame with the chat while no tab is open, with the toggle disabled", async () => {
    renderFrameWithToggle()

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()

    const toggle = await screen.findByRole("button", { name: /hide chat/i })
    expect(toggle).toHaveAttribute("aria-disabled", "true")
    await userEvent.hover(toggle)
    expect(
      await screen.findByText(/cannot be hidden while nothing else is open/i),
    ).toBeInTheDocument()
  })

  it("swaps the frame to the full-frame chat and back, keeping the active tab", async () => {
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    act(() => openSecondTab())
    expect(await within(editorTabStrip()).findAllByRole("tab")).toHaveLength(2)
    expect(chat()).not.toBeVisible()
    const selectedBefore = selectedTabIndex()

    const toggle = screen.getByRole("button", { name: /show chat/i })
    expect(toggle).toHaveAttribute("aria-pressed", "false")
    await userEvent.click(toggle)

    expect(screen.getByTestId("chat-pane")).toHaveAttribute("data-fill", "true")
    expect(screen.queryByRole("tab")).not.toBeInTheDocument()
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()

    const pressed = screen.getByRole("button", { name: /hide chat/i })
    expect(pressed).toHaveAttribute("aria-pressed", "true")
    expect(pressed).not.toHaveAttribute("aria-disabled")
    await userEvent.click(pressed)

    expect(chat()).not.toBeVisible()
    expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(2)
    expect(selectedTabIndex()).toBe(selectedBefore)
    expect(useTabStore.getState().frame.chat).toBe(true)
  })

  it("brings the editor forward when a tab opens while the chat is showing", async () => {
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")
    await userEvent.click(screen.getByRole("button", { name: /show chat/i }))
    expect(screen.getByTestId("chat-pane")).toHaveAttribute("data-fill", "true")

    act(() => openSecondTab())

    expect(chat()).not.toBeVisible()
    expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(2)
    expect(useTabStore.getState().frame.chat).toBe(true)
  })

  it("lands on the filling chat once the last tab closes", async () => {
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    act(() => closeTab())

    expect(await screen.findByTestId("chat-pane")).toHaveAttribute("data-fill", "true")
    expect(screen.getByRole("button", { name: /hide chat/i })).toHaveAttribute(
      "aria-disabled",
      "true",
    )
  })

  it("never reads or writes the persisted desktop chat preference", async () => {
    setFrame({ chat: false })
    renderFrameWithToggle()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    expect(chat()).not.toBeVisible()

    await userEvent.click(screen.getByRole("button", { name: /show chat/i }))
    expect(screen.getByTestId("chat-pane")).toHaveAttribute("data-fill", "true")
    expect(useTabStore.getState().frame.chat).toBe(false)

    await userEvent.click(screen.getByRole("button", { name: /hide chat/i }))
    expect(chat()).not.toBeVisible()
    expect(useTabStore.getState().frame.chat).toBe(false)
  })

  it("mod+alt+B swaps the frame and leaves the persisted preference alone", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    press(true)
    expect(screen.getByTestId("chat-pane")).toHaveAttribute("data-fill", "true")

    press(true)
    expect(chat()).not.toBeVisible()
    expect(useTabStore.getState().frame.chat).toBe(true)
  })
})
