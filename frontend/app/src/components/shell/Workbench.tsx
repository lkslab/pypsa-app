import { useEffect, useRef, useState } from "react"
import { Group, Panel, Separator, type Layout } from "react-resizable-panels"
import { ExternalLink, X } from "lucide-react"
import { isMac } from "@/lib/keys"
import { useRunCompletionNotices } from "@/features/runs/use-run-notices"
import { useActiveTaskCount } from "@/stores/tasks"
import { revealTool } from "@/stores/docks"
import { toggleDock, useToolCtx } from "@/tools/registry"
import type { DockId } from "@/tools/types"
import { ActivityBar } from "./ActivityBar"
import { AppDialogs } from "./AppDialogs"
import { Dock, useDockVisible } from "./Dock"
import { EditorArea } from "./EditorArea"
import { StatusBar } from "./StatusBar"
import { TitleBar } from "./TitleBar"
import { UrlSync } from "./UrlSync"
import { isToolDragData, useToolDropMonitor, type ToolTailDropData } from "./use-tool-drop"
import { useHoverDropTarget } from "./use-edge-drag"
import { cn } from "@/lib/utils"


/**
 * A drop strip over the editor's edge for a dock that is currently unmounted —
 * closed docks can't receive drops, so this stands in for them mid-drag.
 * Dropping appends the tool, which opens the dock (moveTool reveals).
 */
function EdgeDropZone({ dock, className }: { dock: DockId; className: string }) {
  const { ref, over } = useHoverDropTarget<HTMLDivElement>({
    dropData: { type: "tool-tail", dock } satisfies ToolTailDropData,
    canDrop: isToolDragData,
  })

  return (
    <div
      ref={ref}
      data-dock-drop={dock}
      className={cn(
        "z-40 border border-dashed border-primary/40 bg-primary/5",
        over && "border-solid bg-primary/10",
        className,
      )}
    />
  )
}

const BANNER_KEY = "pypsa-dev-banner-dismissed"

/** Pre-1.0 notice above the title bar. Dismissal sticks per browser. */
function DevBanner() {
  const [shown, setShown] = useState(() => localStorage.getItem(BANNER_KEY) !== "1")
  if (!shown) return null

  const dismiss = () => {
    localStorage.setItem(BANNER_KEY, "1")
    setShown(false)
  }

  return (
    <div className="relative flex shrink-0 items-center justify-center bg-primary px-8 py-1.5 text-center text-[13px] text-primary-foreground print:hidden">
      <span>
        This app is in early development. Report bugs or suggest features by opening an{" "}
        <a
          href="https://github.com/PyPSA/pypsa-app/issues"
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-0.5 underline underline-offset-2"
        >
          issue
          <ExternalLink className="size-3" />
        </a>
        .
      </span>
      <button
        onClick={dismiss}
        aria-label="Dismiss"
        className="absolute right-2 rounded-sm p-0.5 hover:bg-white/20"
      >
        <X className="size-4" />
      </button>
    </div>
  )
}

function loadLayout(key: string): Layout | undefined {
  try {
    const raw = localStorage.getItem(key)
    return raw ? (JSON.parse(raw) as Layout) : undefined
  } catch {
    return undefined
  }
}

export function Workbench() {
  // Only meaningful as the initial layout, so read storage once per mount rather
  // than on every render (dock toggles, task counts, drag start/stop).
  const [layout] = useState(() => ({
    h: loadLayout("pypsa-workbench-h"),
    v: loadLayout("pypsa-workbench-v"),
  }))
  const activeTasks = useActiveTaskCount()
  const leftVisible = useDockVisible("left")
  const bottomVisible = useDockVisible("bottom")
  const rightVisible = useDockVisible("right")
  const toolDragging = useToolDropMonitor()

  // A task starting is exactly when you want to see Tasks, wherever it is docked.
  // Only the first one: reopening a dock the user closed because another task in
  // the batch happened to finish is not a reveal they asked for.
  const hadTasks = useRef(false)
  useEffect(() => {
    if (activeTasks > 0 && !hadTasks.current) revealTool("tasks")
    hadTasks.current = activeTasks > 0
  }, [activeTasks])

  // VS Code layout shortcuts: mod+B / mod+J / mod+alt+B.
  const { runsEnabled, assistantEnabled } = useToolCtx()
  // A run outlives the user's attention, so finishing has to announce itself.
  useRunCompletionNotices(runsEnabled)
  useEffect(() => {
    const ctx = { runsEnabled, assistantEnabled }
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.shiftKey) return
      const key = e.key.toLowerCase()
      if (key === "b") {
        e.preventDefault()
        toggleDock(e.altKey ? "right" : "left", ctx)
      } else if (key === "j" && !e.altKey) {
        e.preventDefault()
        toggleDock("bottom", ctx)
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [runsEnabled, assistantEnabled])

  return (
    <div className="flex h-full flex-col">
      <UrlSync />
      <DevBanner />
      <TitleBar />
      <div className="relative flex min-h-0 flex-1">
        <ActivityBar />
        <Group
          orientation="horizontal"
          className="min-h-0 flex-1"
          defaultLayout={layout.h}
          onLayoutChanged={(l) => localStorage.setItem("pypsa-workbench-h", JSON.stringify(l))}
        >
          {leftVisible && (
            <>
              <Panel id="sidebar" defaultSize="260px" minSize="170px" maxSize="40%" collapsible>
                <Dock dock="left" />
              </Panel>
              <Separator className="w-px bg-chrome-border transition-colors hover:bg-primary/60" />
            </>
          )}
          <Panel id="editor-area" minSize="30%">
            <Group
              orientation="vertical"
              defaultLayout={layout.v}
              onLayoutChanged={(l) => localStorage.setItem("pypsa-workbench-v", JSON.stringify(l))}
            >
              <Panel id="editor" minSize="30%">
                <EditorArea />
              </Panel>
              {bottomVisible && (
                <>
                  <Separator className="h-px bg-chrome-border transition-colors hover:bg-primary/60" />
                  <Panel id="panel" defaultSize="220px" minSize="80px" maxSize="70%">
                    <Dock dock="bottom" />
                  </Panel>
                </>
              )}
            </Group>
          </Panel>
          {rightVisible && (
            <>
              <Separator className="w-px bg-chrome-border transition-colors hover:bg-primary/60" />
              <Panel id="secondary" defaultSize="340px" minSize="220px" maxSize="45%" collapsible>
                <Dock dock="right" />
              </Panel>
            </>
          )}
        </Group>
        {toolDragging && !bottomVisible && (
          <EdgeDropZone dock="bottom" className="absolute bottom-0 left-0 right-0 h-10" />
        )}
        {toolDragging && !rightVisible && (
          <EdgeDropZone dock="right" className="absolute inset-y-0 right-0 w-10" />
        )}
      </div>
      <StatusBar />
      <AppDialogs />
    </div>
  )
}
