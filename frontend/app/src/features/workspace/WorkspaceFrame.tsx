/**
 * The workspace shell, the editor on the left and the chat on the right. The
 * project tree lives in the app sidebar now. Which columns are on screen and how
 * wide they sit is the layout store's business, so a reload restores the frame
 * the user left. The caller supplies the editor content and, where the agent is
 * enabled, the chat.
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
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { isMac } from "@/lib/keys"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

/** The frame's key in the layout store's per-surface sizes. */
const SURFACE = "workspace"

/** The one chat toggle, at home in the shell header. Renders nothing where the agent is disabled. */
export function ChatToggle() {
  const open = useWorkspaceLayout((s) => s.chat)
  const toggle = useWorkspaceLayout((s) => s.toggle)
  const { agentEnabled } = useAuth()
  if (!agentEnabled) return null
  const label = open ? "Hide chat" : "Show chat"
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <button
            aria-label={label}
            aria-pressed={open}
            onClick={() => toggle("chat")}
            className={cn(
              "flex size-7 items-center justify-center self-center rounded-sm hover:bg-list-item-hover",
              open ? "text-foreground" : "text-muted-foreground",
            )}
          />
        }
      >
        <PanelRight className="size-4" />
      </TooltipTrigger>
      <TooltipContent side="bottom">{label}</TooltipContent>
    </Tooltip>
  )
}

export function WorkspaceFrame({
  chat,
  children,
}: {
  /** Omitted where the agent is disabled, which leaves the frame one column. */
  chat?: ReactNode
  children: ReactNode
}) {
  // Only meaningful as the initial layout, so read the store once per mount.
  const [layout] = useState(() => useWorkspaceLayout.getState().sizes[SURFACE] as Layout | undefined)
  const chatOpen = useWorkspaceLayout((s) => s.chat)

  // mod+alt+B toggles the chat, mirroring VS Code. The sidebar owns mod+B.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.shiftKey || !e.altKey) return
      if (e.key.toLowerCase() !== "b") return
      e.preventDefault()
      useWorkspaceLayout.getState().toggle("chat")
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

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
      {chat && chatOpen && (
        <>
          <ResizableHandle withHandle />
          <ResizablePanel id="chat" defaultSize="320px" minSize="220px" maxSize="45%" collapsible>
            <Suspense fallback={<Spinner />}>{chat}</Suspense>
          </ResizablePanel>
        </>
      )}
    </ResizablePanelGroup>
  )
}
