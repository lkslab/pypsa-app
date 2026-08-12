/**
 * The one tabbed surface of the app, mounted under /workspace. Editor groups
 * with split view in the middle, the outline on the left, the inspector (and
 * the assistant, where enabled) on the right. Everything else in the app is an
 * ordinary routed page.
 */
import { lazy, Suspense, useEffect, useState } from "react"
import { Group, Panel, Separator, type Layout } from "react-resizable-panels"
import { X } from "lucide-react"
import { Spinner } from "@/components/ui/spinner"
import { EditorArea } from "@/components/shell/EditorArea"
import { UrlSync } from "@/components/shell/UrlSync"
import { isMac } from "@/lib/keys"
import { useFocusedNetworkId } from "@/stores/tabs"
import { clearFocusedSelection, useFocusedSelection } from "@/stores/workspace"
import { useWorkspacePanels, type WorkspacePanel } from "./panels"
import { Inspector } from "./Inspector"

const OutlinePanel = lazy(() => import("./OutlinePanel"))
const AssistantTool = lazy(() => import("@/features/assistant/AssistantTool"))

// Half a panel of mocked answers reads as broken, so the assistant stays hidden
// until it is real.
const ASSISTANT_ENABLED = import.meta.env.VITE_ASSISTANT === "1"

function loadLayout(key: string): Layout | undefined {
  try {
    const raw = localStorage.getItem(key)
    return raw ? (JSON.parse(raw) as Layout) : undefined
  } catch {
    return undefined
  }
}

/** Slim panel chrome: a title and the way to put the panel away. */
function PanelFrame({
  title,
  panel,
  children,
}: {
  title: string
  panel: WorkspacePanel
  children: React.ReactNode
}) {
  const togglePanel = useWorkspacePanels((s) => s.togglePanel)
  return (
    <div className="flex h-full flex-col bg-sidebar">
      <div className="flex h-[35px] shrink-0 items-center border-b border-chrome-border px-3">
        <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{title}</span>
        <button
          aria-label={`Hide ${title.toLowerCase()}`}
          onClick={() => togglePanel(panel)}
          className="ml-auto rounded-sm p-0.5 text-muted-foreground hover:bg-list-item-hover hover:text-foreground"
        >
          <X className="size-3.5" />
        </button>
      </div>
      <div className="min-h-0 flex-1">
        <Suspense fallback={<Spinner />}>{children}</Suspense>
      </div>
    </div>
  )
}

function InspectorPanel() {
  const networkId = useFocusedNetworkId()
  const selection = useFocusedSelection()

  if (!networkId) {
    return <div className="p-4 text-[13px] text-muted-foreground">Open a network to use this panel.</div>
  }
  return <Inspector networkId={networkId} selection={selection} onClose={clearFocusedSelection} />
}

export default function WorkspaceShell() {
  // Only meaningful as the initial layout, so read storage once per mount.
  const [layout] = useState(() => loadLayout("pypsa-workspace-h"))
  const outline = useWorkspacePanels((s) => s.outline)
  const inspector = useWorkspacePanels((s) => s.inspector)

  // mod+alt+B mirrors the old secondary-side-bar shortcut for the inspector.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || !e.altKey || e.shiftKey) return
      if (e.key.toLowerCase() !== "b") return
      e.preventDefault()
      useWorkspacePanels.getState().togglePanel("inspector")
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  return (
    <div className="flex h-full flex-col">
      <UrlSync />
      <Group
        orientation="horizontal"
        className="min-h-0 flex-1"
        defaultLayout={layout}
        onLayoutChanged={(l) => localStorage.setItem("pypsa-workspace-h", JSON.stringify(l))}
      >
        {outline && (
          <>
            <Panel id="outline" defaultSize="240px" minSize="170px" maxSize="40%" collapsible>
              <PanelFrame title="Outline" panel="outline">
                <OutlinePanel />
              </PanelFrame>
            </Panel>
            <Separator className="w-px bg-chrome-border transition-colors hover:bg-primary/60" />
          </>
        )}
        <Panel id="editor-area" minSize="30%">
          <EditorArea />
        </Panel>
        {inspector && (
          <>
            <Separator className="w-px bg-chrome-border transition-colors hover:bg-primary/60" />
            <Panel id="inspector" defaultSize="320px" minSize="220px" maxSize="45%" collapsible>
              <PanelFrame title="Inspector" panel="inspector">
                <InspectorPanel />
              </PanelFrame>
            </Panel>
            {ASSISTANT_ENABLED && (
              <>
                <Separator className="w-px bg-chrome-border transition-colors hover:bg-primary/60" />
                <Panel id="assistant" defaultSize="320px" minSize="220px" maxSize="45%" collapsible>
                  <Suspense fallback={<Spinner />}>
                    <AssistantTool />
                  </Suspense>
                </Panel>
              </>
            )}
          </>
        )}
      </Group>
    </div>
  )
}
