import { Suspense, useEffect, useRef, useState, type ReactNode } from "react"
import { FileStack } from "lucide-react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { ErrorBoundary } from "@/components/ErrorBoundary"
import { Spinner } from "@/components/ui/spinner"
import { KEYS } from "@/lib/keys"
import { TabProvider } from "@/stores/tab-context"
import { activeEntry, openTab, useTabStore, type TabGroup } from "@/stores/tabs"
import { cn } from "@/lib/utils"
import { TAB_CONTENT } from "./editor-content"
import { NotFound } from "./NotFound"
import { TabStrip } from "./TabStrip"
import { isTabDragData, type ContentDropData } from "./use-tab-drop"

/**
 * The content area of a group, doubling as a drop zone for tab drags: the
 * right half of a sole group's content means "split right", anywhere else
 * means "move into this group" (VS Code). A tint overlay previews the outcome.
 */
function ContentDropZone({ groupId, children }: { groupId: string; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  const [region, setRegion] = useState<ContentDropData["region"] | null>(null)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    return dropTargetForElements({
      element: el,
      canDrop: ({ source }) => {
        if (!isTabDragData(source.data)) return false
        // Dragging the sole tab of the sole group in here could only rebuild
        // the same layout — don't even light up.
        const s = useTabStore.getState()
        const from = s.groups.find((g) => g.id === source.data.groupId)
        return !(s.groups.length === 1 && source.data.groupId === groupId && from?.entries.length === 1)
      },
      getData: ({ input, element }): ContentDropData => {
        const soleGroup = useTabStore.getState().groups.length === 1
        const rect = element.getBoundingClientRect()
        const region = soleGroup && input.clientX > rect.left + rect.width / 2 ? "split-right" : "center"
        return { type: "content", groupId, region }
      },
      onDrag: ({ self, source }) => {
        const next = (self.data as ContentDropData).region
        // A same-group center drop returns the tab to its place — no overlay.
        setRegion(next === "center" && source.data.groupId === groupId ? null : next)
      },
      onDragLeave: () => setRegion(null),
      onDrop: () => setRegion(null),
    })
  }, [groupId])

  return (
    <div ref={ref} data-content-drop={groupId} className="relative min-h-0 flex-1 overflow-hidden">
      {children}
      {region && (
        <div
          data-drop-region={region}
          className={cn(
            "pointer-events-none absolute inset-y-0 right-0 z-20 border border-primary/40 bg-primary/10",
            region === "split-right" ? "w-1/2" : "left-0",
          )}
        />
      )}
    </div>
  )
}

/** The empty workbench: a sole group whose last tab was closed. */
function EmptyEditor() {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 p-8 text-center">
      <FileStack className="size-8 text-muted-foreground/50" />
      <div>
        <p className="font-medium">No editor open</p>
        <p className="text-sm text-muted-foreground">
          Press <kbd className="rounded-sm border border-border px-1 font-mono text-xs">{KEYS.palette}</kbd> to open
          the command palette.
        </p>
      </div>
      <button
        onClick={() => openTab({ kind: "networks" })}
        className="text-sm text-primary underline underline-offset-4"
      >
        Browse networks
      </button>
    </div>
  )
}

/**
 * An editor group is a tab strip and the content of its active tab. Clicking
 * anywhere inside focuses the group. A group with no tabs at all is the empty
 * workbench; one that merely lacks an active tab is showing an unresolvable
 * URL, which is exactly the notFound case.
 */
export function EditorGroup({ group, notFound = false }: { group: TabGroup; notFound?: boolean }) {
  const isFocused = useTabStore((s) => s.focusedGroupId === group.id)
  const entry = activeEntry(group)
  const Content = entry && TAB_CONTENT[entry.desc.kind]

  return (
    <div
      data-editor-group={group.id}
      className="flex h-full flex-col bg-editor"
      onPointerDownCapture={() => useTabStore.getState().focusGroup(group.id)}
    >
      <TabStrip group={group} />
      {group.entries.length === 0 ? (
        <EmptyEditor />
      ) : notFound || !entry || !Content ? (
        <NotFound />
      ) : (
        // Keyed by the tab: content never has to handle its artifact changing under it.
        <TabProvider key={entry.key} groupId={group.id} entry={entry} isFocused={isFocused}>
          <ContentDropZone groupId={group.id}>
            <ErrorBoundary>
              <Suspense fallback={<Spinner />}>
                <Content />
              </Suspense>
            </ErrorBoundary>
          </ContentDropZone>
        </TabProvider>
      )}
    </div>
  )
}
