import { Suspense, useEffect, useRef, useState, type ReactNode } from "react"
import { Link } from "react-router"
import { FileStack } from "lucide-react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Kbd } from "@/components/ui/kbd"
import { Spinner } from "@/components/ui/spinner"
import { KEYS } from "@/lib/keys"
import { NotFound } from "@/components/NotFound"
import { cn } from "@/lib/utils"
import { kindOf } from "./kinds"
import { OwnerGuard } from "./OwnerGuard"
import { TabProvider } from "./TabProvider"
import { activeEntry, focusedGroupIdOf, groupsOf, useTabStore, type TabGroup } from "./store"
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
        const groups = groupsOf(useTabStore.getState())
        const from = groups.find((g) => g.id === source.data.groupId)
        return !(
          groups.length === 1 &&
          source.data.groupId === groupId &&
          from?.entries.length === 1
        )
      },
      getData: ({ input, element }): ContentDropData => {
        const soleGroup = groupsOf(useTabStore.getState()).length === 1
        const rect = element.getBoundingClientRect()
        const region =
          soleGroup && input.clientX > rect.left + rect.width / 2 ? "split-right" : "center"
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
      <div className="isolate h-full min-h-0">{children}</div>
      {region && (
        <div
          data-drop-region={region}
          className={cn(
            "pointer-events-none absolute inset-y-0 right-0 z-overlay border border-primary/40 bg-primary/10",
            region === "split-right" ? "w-1/2" : "left-0",
          )}
        />
      )}
    </div>
  )
}

/** The empty workspace, no groups at all or a sole group whose last tab was closed. */
export function EmptyEditor() {
  return (
    <Empty className="h-full border-0 bg-editor">
      <EmptyHeader>
        <EmptyMedia variant="icon">
          <FileStack />
        </EmptyMedia>
        <EmptyTitle>No editor open</EmptyTitle>
        <EmptyDescription>Open something from the sidebar.</EmptyDescription>
        <EmptyDescription>
          Press <Kbd>{KEYS.palette}</Kbd> to open the command palette.
        </EmptyDescription>
      </EmptyHeader>
      <EmptyContent>
        <Button variant="link" render={<Link to="/projects" />}>
          Browse projects
        </Button>
      </EmptyContent>
    </Empty>
  )
}

/**
 * An editor group is a tab strip and the content of its active tab. Clicking
 * anywhere inside focuses the group. A group with no tabs at all is the empty
 * workbench; one that merely lacks an active tab is showing an unresolvable
 * URL, which is exactly the notFound case.
 */
export function EditorGroup({
  group,
  notFound = false,
  trailing,
}: {
  group: TabGroup
  notFound?: boolean
  trailing?: ReactNode
}) {
  const isFocused = useTabStore((s) => focusedGroupIdOf(s) === group.id)
  const entry = activeEntry(group)
  const Content = entry && kindOf(entry.desc).content

  return (
    <div
      data-editor-group={group.id}
      className="flex h-full flex-col bg-editor"
      onPointerDownCapture={() => useTabStore.getState().focusGroup(group.id)}
    >
      <TabStrip group={group} trailing={trailing} />
      {group.entries.length === 0 ? (
        <EmptyEditor />
      ) : notFound || !entry || !Content ? (
        <NotFound variant="link" className="bg-editor" />
      ) : (
        // Keyed by the tab: content never has to handle its artifact changing under it.
        <TabProvider key={entry.key} groupId={group.id} entry={entry} isFocused={isFocused}>
          <ContentDropZone groupId={group.id}>
            <QueryBoundary
              notFound={null}
              onNotFound={() => useTabStore.getState().close(group.id, entry.key)}
            >
              <OwnerGuard groupId={group.id} entry={entry}>
                <QueryBoundary notFound={<NotFound variant="link" className="bg-editor" />}>
                  <Suspense fallback={<Spinner />}>
                    <Content />
                  </Suspense>
                </QueryBoundary>
              </OwnerGuard>
            </QueryBoundary>
          </ContentDropZone>
        </TabProvider>
      )}
    </div>
  )
}
