/**
 * EditorColumn, EditorArea plus the dockable runs pane. EditorArea, RunsPane
 * and useAutoOpenRunsPane are stubbed so these tests exercise only the
 * column's own layout decisions (open/closed, maximized, chat-fill, mod+J),
 * each of which has its own dedicated tests elsewhere.
 */
import { act, render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { EditorColumn } from "./EditorColumn"

let chatFill = false

vi.mock("./use-chat-fill", () => ({
  useChatFill: () => chatFill,
}))

vi.mock("@/components/shell/EditorArea", () => ({
  EditorArea: () => <div data-testid="editor-area" />,
}))

const useAutoOpenRunsPane = vi.fn()

vi.mock("@/features/runs", () => ({
  useAutoOpenRunsPane: (projectId: string) => useAutoOpenRunsPane(projectId),
  RunsPane: ({
    projectId,
    maximized,
    onToggleMaximize,
  }: {
    projectId: string
    maximized?: boolean
    onToggleMaximize?: () => void
  }) => (
    <div data-testid="runs-pane" data-project-id={projectId} data-maximized={String(!!maximized)}>
      <button type="button" onClick={onToggleMaximize}>
        {maximized ? "Restore" : "Maximize"}
      </button>
    </div>
  ),
}))

vi.mock("@/components/ui/resizable", () => ({
  ResizablePanelGroup: ({
    orientation,
    defaultLayout,
    children,
  }: {
    orientation?: string
    defaultLayout?: unknown
    children?: React.ReactNode
  }) => (
    <div
      data-testid="panel-group"
      data-orientation={orientation}
      data-default-layout={JSON.stringify(defaultLayout)}
    >
      {children}
    </div>
  ),
  ResizablePanel: ({
    id,
    defaultSize,
    minSize,
    children,
  }: {
    id?: string
    defaultSize?: string
    minSize?: string
    children?: React.ReactNode
  }) => (
    <div data-testid={id} data-default-size={defaultSize} data-min-size={minSize}>
      {children}
    </div>
  ),
  ResizableHandle: () => <div data-testid="resize-handle" />,
}))

const PROJECT_ID = "p1"

beforeEach(() => {
  chatFill = false
  useAutoOpenRunsPane.mockClear()
  useWorkspaceLayout.setState({ runs: false, sizes: {} })
})

describe("EditorColumn", () => {
  it("renders EditorArea alone while the runs panel is closed", () => {
    render(<EditorColumn projectId={PROJECT_ID} />)

    expect(screen.getByTestId("editor-area")).toBeInTheDocument()
    expect(screen.queryByTestId("runs-pane")).not.toBeInTheDocument()
  })

  it("splits editor and pane once the runs panel opens", () => {
    useWorkspaceLayout.setState({ runs: true })
    render(<EditorColumn projectId={PROJECT_ID} />)

    expect(screen.getByTestId("panel-group")).toHaveAttribute("data-orientation", "vertical")
    expect(screen.getByTestId("editor-area")).toBeInTheDocument()
    expect(screen.getAllByTestId("runs-pane").at(-1)).toHaveAttribute("data-project-id", PROJECT_ID)
  })

  it("never renders the pane while the chat fills the frame, even with runs open", () => {
    chatFill = true
    useWorkspaceLayout.setState({ runs: true })
    render(<EditorColumn projectId={PROJECT_ID} />)

    expect(screen.getByTestId("editor-area")).toBeInTheDocument()
    expect(screen.queryByTestId("runs-pane")).not.toBeInTheDocument()
  })

  it("carries sizes persisted under the runs-pane surface key", () => {
    const layout = { sizes: [65, 35] }
    useWorkspaceLayout.setState({ runs: true, sizes: { "runs-pane": layout } })
    render(<EditorColumn projectId={PROJECT_ID} />)

    expect(screen.getByTestId("panel-group")).toHaveAttribute("data-default-layout", JSON.stringify(layout))
  })

  it("Maximize hides the editor, rendering the pane alone, and Restore brings the editor back", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    useWorkspaceLayout.setState({ runs: true })
    render(<EditorColumn projectId={PROJECT_ID} />)

    await userEvent.click(screen.getByRole("button", { name: "Maximize" }))

    expect(screen.queryByTestId("editor-area")).not.toBeInTheDocument()
    // No wrapping ResizablePanel once maximized, only the RunsPane stub's own testid.
    expect(screen.getByTestId("runs-pane")).toHaveAttribute("data-maximized", "true")

    await userEvent.click(screen.getByRole("button", { name: "Restore" }))

    expect(screen.getByTestId("editor-area")).toBeInTheDocument()
    expect(screen.getAllByTestId("runs-pane").at(-1)).toHaveAttribute("data-maximized", "false")
  })

  it("keeps a height dragged mid-session through maximize/restore, since EditorColumn itself never remounts", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    useWorkspaceLayout.setState({ runs: true, sizes: {} })
    render(<EditorColumn projectId={PROJECT_ID} />)

    // The user drags the handle after mount, onLayoutChanged persists it.
    const dragged = { sizes: [70, 30] }
    act(() => {
      useWorkspaceLayout.getState().setSizes("runs-pane", dragged)
    })

    await userEvent.click(screen.getByRole("button", { name: "Maximize" }))
    await userEvent.click(screen.getByRole("button", { name: "Restore" }))

    expect(screen.getByTestId("panel-group")).toHaveAttribute(
      "data-default-layout",
      JSON.stringify(dragged),
    )
  })

  it("keeps a height dragged mid-session through Close pane/mod+J", async () => {
    useWorkspaceLayout.setState({ runs: true, sizes: {} })
    render(<EditorColumn projectId={PROJECT_ID} />)

    const dragged = { sizes: [45, 55] }
    act(() => {
      useWorkspaceLayout.getState().setSizes("runs-pane", dragged)
    })

    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "j", ctrlKey: true, metaKey: true }))
    })
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "j", ctrlKey: true, metaKey: true }))
    })

    expect(screen.getByTestId("panel-group")).toHaveAttribute(
      "data-default-layout",
      JSON.stringify(dragged),
    )
  })

  it("mod+J shows a closed pane and hides it again", () => {
    render(<EditorColumn projectId={PROJECT_ID} />)
    expect(screen.queryByTestId("runs-pane")).not.toBeInTheDocument()

    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "j", ctrlKey: true, metaKey: true }))
    })
    expect(useWorkspaceLayout.getState().runs).toBe(true)

    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "j", ctrlKey: true, metaKey: true }))
    })
    expect(useWorkspaceLayout.getState().runs).toBe(false)
  })

  it("mounts useAutoOpenRunsPane with the column's own project", () => {
    render(<EditorColumn projectId={PROJECT_ID} />)
    expect(useAutoOpenRunsPane).toHaveBeenCalledWith(PROJECT_ID)
  })
})
