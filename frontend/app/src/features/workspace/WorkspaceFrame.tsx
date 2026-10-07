/**
 * The workspace frame, one of three layouts depending on whether the editor has
 * anything open and whether the chat is showing, all rendered from one stable
 * tree so switching layouts never remounts the chat. An empty editor in an untouched
 * project hands the whole frame to the chat, full width - there is nothing else
 * to look at yet. Once a tab is open, or the project has any content, the frame
 * splits the editor and the chat side by side (draggable, remembered per
 * session), or shows the editor alone when the chat is closed. On mobile there
 * is never a split. The header toggle swaps the whole frame between the editor
 * and the full-frame chat, driven by the non-persisted mobile view rather than
 * the desktop preference, and opening a tab brings the editor forward. The
 * project tree lives in the app sidebar, not here.
 */
import { Activity, Suspense, useEffect, useState, type ReactNode } from "react"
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
 * persisted chat preference. Below `md` it swaps the frame between the editor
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
  // Read once, at the group's mount: the group keeps its own layout from then on.
  const [layout] = useState(() => useWorkspaceLayout.getState().sizes[SURFACE] as Layout | undefined)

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

  // One tree whatever the layout: the chat and the editor each render exactly
  // once, so a layout change never remounts them and the draft, scroll and open
  // blocks inside survive. A hidden pane is an Activity, which unmounts its
  // effects (the chat's live stream closes) but keeps its state and DOM. The
  // group unregisters a hidden panel and lays the other out at 100%, restoring
  // the dragged split from its own cache when both return.
  const split = !!chat && !chatFill && chatOpen && !isMobile
  const chatVisible = chatFill || (isMobile ? mobileChat : chatOpen)
  const editorVisible = !chat || (!chatFill && !(isMobile && mobileChat) && (isMobile || !chatOpen || split))

  return (
    <ResizablePanelGroup
      orientation="horizontal"
      className="min-h-0 flex-1"
      defaultLayout={layout}
      onLayoutChanged={(l) => {
        // A lone panel's 100% layout must not overwrite the saved split.
        if ("editor-area" in l && "chat" in l) useWorkspaceLayout.getState().setSizes(SURFACE, l)
      }}
    >
      <Activity key="editor" mode={editorVisible ? "visible" : "hidden"}>
        <ResizablePanel id="editor-area" minSize="30%">
          {children}
        </ResizablePanel>
      </Activity>
      {split && <ResizableHandle key="handle" />}
      {chat && (
        <Activity key="chat" mode={chatVisible ? "visible" : "hidden"}>
          <ResizablePanel id="chat" defaultSize="50%" minSize="220px" collapsible>
            <Suspense fallback={<Spinner />}>{chat({ fill: !split })}</Suspense>
          </ResizablePanel>
        </Activity>
      )}
    </ResizablePanelGroup>
  )
}
