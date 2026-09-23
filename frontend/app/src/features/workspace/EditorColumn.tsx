/**
 * The editor column. EditorArea plus the dockable runs pane docked beneath
 * it. The pane's own vertical split persists to sizes["runs-pane"], the same
 * way WorkspaceSplit persists the editor/chat split. WorkspaceFrame itself
 * unmounts this column while the chat fills the frame, so it only has to
 * decide open vs. closed here. Maximizing is ephemeral component state,
 * owned here since only EditorColumn can decide whether the editor above
 * the pane renders at all.
 */
import { useEffect, useState } from "react"
import { EditorArea } from "@/components/shell/EditorArea"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup, type Layout } from "@/components/ui/resizable"
import { RunsPane, useAutoOpenRunsPane } from "@/features/runs"
import { isMac } from "@/lib/keys"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

/** The vertical split's key in the layout store's per-surface sizes. */
const SURFACE = "runs-pane"

export function EditorColumn({ projectId }: { projectId: string }) {
  useAutoOpenRunsPane(projectId)
  const runsOpen = useWorkspaceLayout((s) => s.runs)
  const [maximized, setMaximized] = useState(false)
  // Read fresh on every render, unlike WorkspaceSplit's mount-time useState.
  // WorkspaceSplit itself remounts on its own state changes, but EditorColumn
  // does not - only the ResizablePanelGroup below does (Close pane, mod+J,
  // Maximize/Restore), and it only consults defaultLayout at its own mount.
  // A stale mount-time value here would snap every reopen back to whatever
  // was persisted when EditorColumn first mounted, dropping any later drag.
  const layout = useWorkspaceLayout.getState().sizes[SURFACE] as Layout | undefined

  // Maximized is ephemeral and EditorColumn never remounts, so closing the
  // pane (Close pane, mod+J) has to drop it explicitly - otherwise a later
  // reopen renders the pane alone with the editor gone, since maximized was
  // still true from before the pane closed.
  useEffect(() => {
    if (!runsOpen) setMaximized(false)
  }, [runsOpen])

  // mod+J toggles the pane, mirroring WorkspaceFrame's own mod+alt+B for chat.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.shiftKey || e.altKey) return
      if (e.key.toLowerCase() !== "j") return
      e.preventDefault()
      useWorkspaceLayout.getState().toggle("runs")
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  if (!runsOpen) return <EditorArea />

  if (maximized) {
    return <RunsPane projectId={projectId} maximized onToggleMaximize={() => setMaximized(false)} />
  }

  return (
    <ResizablePanelGroup
      orientation="vertical"
      className="min-h-0 flex-1"
      defaultLayout={layout}
      onLayoutChanged={(l) => useWorkspaceLayout.getState().setSizes(SURFACE, l)}
    >
      <ResizablePanel id="editor" minSize="20%">
        <EditorArea />
      </ResizablePanel>
      <ResizableHandle />
      <ResizablePanel id="pane" defaultSize="30%" minSize="120px">
        <RunsPane projectId={projectId} onToggleMaximize={() => setMaximized(true)} />
      </ResizablePanel>
    </ResizablePanelGroup>
  )
}
