/**
 * The workspace frame, one of three states depending on whether the editor has
 * anything open and whether the chat is showing. An empty editor in an untouched
 * project hands the whole frame to the chat, full width - there is nothing else
 * to look at yet. Once a tab is open, or the project has any content, the frame
 * splits the editor and the chat side by side (draggable, remembered per
 * session), or shows the editor alone when the chat is closed or off-screen.
 * The project tree lives in the app sidebar, not here.
 */
import { Suspense, useEffect, useState, type ReactNode } from "react"
import { PanelRight } from "lucide-react"
import { matchPath, useLocation } from "react-router"
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
  type Layout,
} from "@/components/ui/resizable"
import { Spinner } from "@/components/ui/spinner"
import { IconButton } from "@/components/icon-button"
import { useIsMobile } from "@/hooks/use-mobile"
import { useProjectContents } from "@/lib/api/queries"
import { isMac, KEYS } from "@/lib/keys"
import { cn } from "@/lib/utils"
import { isEditorEmpty, resolvePage, useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

/** The split's key in the layout store's per-surface sizes. */
const SURFACE = "workspace-split"

/** The four lists `useProjectContents` returns, all empty for an untouched project. */
const CONTENT_LISTS = ["networks", "runs", "reports", "sessions"] as const

/**
 * Whether the editor is empty and the active project has nothing in it yet.
 * Loading counts as untouched too, so a fresh project doesn't flash the
 * overview before settling back to empty. This is the one state where the
 * chat fills the whole frame and cannot be hidden, shared by the frame, the
 * split condition and the toggle so they never disagree. A run page is exempt:
 * it addresses one specific artifact rather than the project's aggregate
 * contents, so it must render (or its own error/redirect state) even when a
 * mis-filed link names a project the run does not otherwise appear to belong to.
 */
function useChatFill(): boolean {
  const editorEmpty = useTabStore(isEditorEmpty)
  const { pathname, search } = useLocation()
  const projectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId
  const { data: contents, isLoading } = useProjectContents(projectId)
  if (resolvePage(pathname, search)?.page.kind === "run") return false
  const untouched = isLoading || !contents || CONTENT_LISTS.every((key) => contents[key].length === 0)
  return editorEmpty && untouched
}

/**
 * The one chat toggle, at home in the shell header. Renders nothing below
 * `md`. Disabled (but still hoverable, for the tooltip) in the chat-fill
 * state, since the chat already fills the frame there and cannot be hidden.
 */
export function ChatToggle() {
  const open = useWorkspaceLayout((s) => s.chat)
  const toggle = useWorkspaceLayout((s) => s.toggle)
  const isMobile = useIsMobile()
  const chatFill = useChatFill()
  if (isMobile) return null

  if (chatFill) {
    return (
      <IconButton
        label="Hide chat"
        hint="The chat cannot be hidden while nothing else is open"
        shortcut={KEYS.chat}
        side="bottom"
        aria-pressed={true}
        aria-disabled={true}
        onClick={() => {}}
        className="cursor-not-allowed self-center text-foreground opacity-60"
      >
        <PanelRight className="size-4" />
      </IconButton>
    )
  }

  const label = open ? "Hide chat" : "Show chat"
  return (
    <IconButton
      label={label}
      shortcut={KEYS.chat}
      side="bottom"
      aria-pressed={open}
      onClick={() => toggle("chat")}
      className={cn("self-center", open ? "text-foreground" : "text-muted-foreground")}
    >
      <PanelRight className="size-4" />
    </IconButton>
  )
}

/** The editor and the chat, side by side, draggable and remembered per session. */
function WorkspaceSplit({
  chat,
  children,
}: {
  chat: (opts: { fill: boolean }) => ReactNode
  children: ReactNode
}) {
  // Read at mount so a remount (last tab closed, a new one opened) snaps to the
  // latest dragged width instead of a stale closure.
  const [layout] = useState(() => useWorkspaceLayout.getState().sizes[SURFACE] as Layout | undefined)

  return (
    <ResizablePanelGroup
      orientation="horizontal"
      className="min-h-0 flex-1"
      defaultLayout={layout}
      onLayoutChanged={(l) => useWorkspaceLayout.getState().setSizes(SURFACE, l)}
    >
      <ResizablePanel id="editor-area" minSize="30%">
        {children}
      </ResizablePanel>
      <ResizableHandle />
      <ResizablePanel id="chat" defaultSize="50%" minSize="220px" collapsible>
        <Suspense fallback={<Spinner />}>{chat({ fill: false })}</Suspense>
      </ResizablePanel>
    </ResizablePanelGroup>
  )
}

export function WorkspaceFrame({
  chat,
  children,
}: {
  /** Called with fill=true when the chat is the only column. */
  chat?: (opts: { fill: boolean }) => ReactNode
  children: ReactNode
}) {
  const chatFill = useChatFill()
  const chatOpen = useWorkspaceLayout((s) => s.chat)
  const isMobile = useIsMobile()

  // mod+alt+B toggles the chat, mirroring VS Code. The sidebar owns mod+B. A
  // no-op in the chat-fill state - the chat already fills the frame there.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.shiftKey || !e.altKey) return
      if (e.key.toLowerCase() !== "b") return
      e.preventDefault()
      if (chatFill) return
      useWorkspaceLayout.getState().toggle("chat")
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [chatFill])

  if (chat && chatFill) {
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        <Suspense fallback={<Spinner />}>{chat({ fill: true })}</Suspense>
      </div>
    )
  }

  if (chat && !chatFill && chatOpen && !isMobile) {
    return <WorkspaceSplit chat={chat}>{children}</WorkspaceSplit>
  }

  return <div className="flex min-h-0 flex-1 flex-col">{children}</div>
}
