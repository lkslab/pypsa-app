/**
 * The workspace frame, one of three states depending on whether the editor has
 * anything open and whether the chat is showing. An empty editor hands the whole
 * frame to the chat, full width - there is nothing else to look at yet. Once a
 * tab is open the frame splits the editor and the chat side by side (draggable,
 * remembered per session), or shows the editor alone when the chat is closed,
 * off-screen, or the agent is disabled. The project tree lives in the app
 * sidebar, not here.
 */
import { Suspense, useEffect, useState, type ReactNode } from "react"
import { PanelRight } from "lucide-react"
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
  type Layout,
} from "@/components/ui/resizable"
import { Spinner } from "@/components/ui/spinner"
import { IconButton } from "@/components/icon-button"
import { useIsMobile } from "@/hooks/use-mobile"
import { isMac, KEYS } from "@/lib/keys"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"
import { isEditorEmpty, useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

/** The split's key in the layout store's per-surface sizes. */
const SURFACE = "workspace-split"

/**
 * The one chat toggle, at home in the shell header. Renders nothing where the
 * agent is disabled or below `md`. Disabled (but still hoverable, for the
 * tooltip) while the editor is empty, since the chat already fills the frame
 * there and cannot be hidden.
 */
export function ChatToggle() {
  const open = useWorkspaceLayout((s) => s.chat)
  const toggle = useWorkspaceLayout((s) => s.toggle)
  const { agentEnabled } = useAuth()
  const isMobile = useIsMobile()
  const editorEmpty = useTabStore(isEditorEmpty)
  if (!agentEnabled || isMobile) return null

  if (editorEmpty) {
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
  /** Omitted where the agent is disabled. Called with fill=true when the chat is the only column. */
  chat?: (opts: { fill: boolean }) => ReactNode
  children: ReactNode
}) {
  const editorEmpty = useTabStore(isEditorEmpty)
  const chatOpen = useWorkspaceLayout((s) => s.chat)
  const isMobile = useIsMobile()

  // mod+alt+B toggles the chat, mirroring VS Code. The sidebar owns mod+B. A
  // no-op while the editor is empty - the chat already fills the frame there.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.shiftKey || !e.altKey) return
      if (e.key.toLowerCase() !== "b") return
      e.preventDefault()
      if (isEditorEmpty(useTabStore.getState())) return
      useWorkspaceLayout.getState().toggle("chat")
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  if (chat && editorEmpty) {
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        <Suspense fallback={<Spinner />}>{chat({ fill: true })}</Suspense>
      </div>
    )
  }

  if (chat && !editorEmpty && chatOpen && !isMobile) {
    return <WorkspaceSplit chat={chat}>{children}</WorkspaceSplit>
  }

  return <div className="flex min-h-0 flex-1 flex-col">{children}</div>
}
