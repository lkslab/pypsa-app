/**
 * The workspace frame, one of three states depending on whether the editor has
 * anything open and whether the chat is showing. An empty editor in an untouched
 * project hands the whole frame to the chat, full width - there is nothing else
 * to look at yet. Once a tab is open, or the project has any content, the frame
 * splits the editor and the chat side by side (draggable, remembered per
 * session), or shows the editor alone when the chat is closed. On mobile there
 * is never a split: the header toggle swaps the whole frame between the editor
 * and the full-frame chat, driven by the non-persisted mobile view rather than
 * the desktop preference, and opening a tab brings the editor forward. The
 * project tree lives in the app sidebar, not here.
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
import { useMobileView } from "@/stores/mobile-view"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { useChatFill } from "./use-chat-fill"

/** The split's key in the layout store's per-surface sizes. */
const SURFACE = "workspace-split"

/**
 * The one chat toggle, at home in the shell header. Disabled (but still
 * hoverable, for the tooltip) in the chat-fill state, since the chat already
 * fills the frame there and cannot be hidden. On desktop it toggles the
 * persisted chat preference; below `md` it swaps the frame between the editor
 * and the full-frame chat via the non-persisted mobile view instead.
 */
export function ChatToggle() {
  const desktopOpen = useWorkspaceLayout((s) => s.chat)
  const toggle = useWorkspaceLayout((s) => s.toggle)
  const isMobile = useIsMobile()
  const chatFill = useChatFill()
  const mobileChat = useMobileView((s) => s.view === "chat")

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
        className="self-center"
      >
        <PanelRight className="size-4" />
      </IconButton>
    )
  }

  const showing = isMobile ? mobileChat : desktopOpen
  return (
    <IconButton
      label={showing ? "Hide chat" : "Show chat"}
      shortcut={KEYS.chat}
      side="bottom"
      aria-pressed={showing}
      onClick={() => (isMobile ? useMobileView.getState().toggle() : toggle("chat"))}
      variant={showing ? "ghost" : "muted"}
      className="self-center"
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
  const mobileChat = useMobileView((s) => s.view === "chat")

  // mod+alt+B toggles the chat, mirroring VS Code. The sidebar owns mod+B. A
  // no-op in the chat-fill state - the chat already fills the frame there. On
  // mobile it swaps the mobile view, leaving the desktop preference alone.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.shiftKey || !e.altKey) return
      if (e.key.toLowerCase() !== "b") return
      e.preventDefault()
      if (chatFill) return
      if (isMobile) useMobileView.getState().toggle()
      else useWorkspaceLayout.getState().toggle("chat")
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [chatFill, isMobile])

  if (chat && chatFill) {
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        <Suspense fallback={<Spinner />}>{chat({ fill: true })}</Suspense>
      </div>
    )
  }

  // Mobile with a tab open and the chat toggled on: the chat takes the whole
  // frame, the tabs stay in the store for the swap back.
  if (chat && isMobile && mobileChat) {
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
