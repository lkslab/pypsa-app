import { useEffect, useRef, type ReactNode } from "react"
import { X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/components/ui/context-menu"
import { UnseenDot } from "@/components/unseen-dot"
import { cn } from "@/lib/utils"
import { combine } from "@atlaskit/pragmatic-drag-and-drop/combine"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { autoScrollForElements } from "@atlaskit/pragmatic-drag-and-drop-auto-scroll/element"
import { isTabDragData, type TabDragData, type TailDropData } from "./use-tab-drop"
import { useEdgeDraggable } from "./use-edge-drag"
import { closeOthers, closeTab } from "./close"
import { focusedGroupIdOf, groupsOf, useTabStore, type TabGroup } from "./store"
import { unseenLabels, useUnseen } from "./attention"
import { kindOf, type TabDescriptor } from "./kinds"
import type { TabEntry } from "./types"

/** A tab's icon, name and trailing status, all from its kind, which never changes, so the name hook is stable. */
function TabLabel({ desc }: { desc: TabDescriptor }) {
  const kind = kindOf(desc)
  const name = kind.useName(desc)
  return (
    <>
      <kind.Icon className="size-3.5 shrink-0 opacity-60" />
      <span className="truncate">{name ?? "…"}</span>
      {kind.Glyph && <kind.Glyph desc={desc} />}
    </>
  )
}

function Tab({
  groupId,
  entry,
  index,
  active,
  focused,
  onlyTab,
  soleGroup,
}: {
  groupId: string
  entry: TabEntry
  index: number
  active: boolean
  /** Whether this tab's group is the focused one — an unfocused active tab dims. */
  focused: boolean
  /** The group's only tab. */
  onlyTab: boolean
  /** No second group exists (yet). */
  soleGroup: boolean
}) {
  // Actions off getState(), not the hook: subscribing here re-renders every tab in
  // every group on any tab-state patch, per keystroke in a table's search box.
  // close/closeOthers go through the guard rather than the store, so a tab holding
  // edits that exist nowhere else cannot be closed by accident.
  const { activate, splitRight, moveToOtherGroup } = useTabStore.getState()
  const data: TabDragData = { type: "tab", groupId, key: entry.key, index }
  const { ref, dragging, closestEdge } = useEdgeDraggable<HTMLDivElement>({
    dragData: data,
    dropData: data,
    allowedEdges: ["left", "right"],
    canDrop: isTabDragData,
    isSelf: (source) => source.key === entry.key && source.groupId === groupId,
  })

  const close = () => closeTab(groupId, entry.key)
  const unseen = useUnseen(entry.key)
  const labels = unseenLabels(entry.desc, unseen)
  const glow = unseen.length > 0

  return (
    <ContextMenu>
      <ContextMenuTrigger
        render={
          <div
            ref={ref}
            role="tab"
            aria-selected={active}
            tabIndex={0}
            onClick={() => activate(groupId, entry.key)}
            onKeyDown={(e) => {
              // Keys from the Close button bubble up here; leave them to the button.
              if (e.target !== e.currentTarget) return
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault()
                activate(groupId, entry.key)
              } else if (e.key === "Delete") {
                close()
              }
            }}
            onAuxClick={(e) => {
              if (e.button === 1) close()
            }}
            className={cn(
              "group relative flex h-full max-w-52 shrink-0 cursor-pointer select-none items-center gap-1.5 border-r border-chrome-border px-3 text-panel focus-visible:-outline-offset-2",
              active ? "bg-editor" : "bg-chrome",
              active
                ? focused
                  ? "text-foreground"
                  : "text-muted-foreground"
                : "text-muted-foreground hover:text-foreground",
              glow ? "shadow-tab-unseen" : active && focused && "shadow-tab-active",
              dragging && "opacity-40",
            )}
          />
        }
      >
        {closestEdge && (
          <span
            className={cn(
              "pointer-events-none absolute inset-y-0 z-overlay w-0.5 bg-primary",
              closestEdge === "left" ? "-left-px" : "-right-px",
            )}
          />
        )}
        <TabLabel desc={entry.desc} />
        {labels.map((label) => (
          <UnseenDot key={label} label={label} />
        ))}
        <span className={cn("ml-1 flex", !active && "opacity-0 group-hover:opacity-100")}>
          <IconButton
            label="Close tab"
            size="icon-xs"
            onClick={(e) => {
              e.stopPropagation()
              close()
            }}
          >
            <X className="size-3.5" />
          </IconButton>
        </span>
      </ContextMenuTrigger>
      <ContextMenuContent>
        <ContextMenuItem onClick={close}>Close</ContextMenuItem>
        <ContextMenuItem onClick={() => closeOthers(groupId, entry.key)} disabled={onlyTab}>
          Close others
        </ContextMenuItem>
        <ContextMenuSeparator />
        <ContextMenuItem onClick={() => splitRight(groupId, entry.key)}>
          Split right
        </ContextMenuItem>
        {/* Moving the sole group's only tab out would just recreate the same layout. */}
        <ContextMenuItem
          onClick={() => moveToOtherGroup(groupId, entry.key)}
          disabled={onlyTab && soleGroup}
        >
          Move to other group
        </ContextMenuItem>
      </ContextMenuContent>
    </ContextMenu>
  )
}

export function TabStrip({ group, trailing }: { group: TabGroup; trailing?: ReactNode }) {
  const focused = useTabStore((s) => focusedGroupIdOf(s) === group.id)
  const soleGroup = useTabStore((s) => groupsOf(s).length === 1)
  const listRef = useRef<HTMLDivElement>(null)

  // Tabs are drop targets with a left/right edge; the strip itself catches
  // drops past the last tab — from either group. The single monitor in
  // EditorArea (useTabDropMonitor) resolves every drop to a store mutation.
  useEffect(() => {
    const list = listRef.current
    if (!list) return
    const data: TailDropData = { type: "tail", groupId: group.id }
    return combine(
      dropTargetForElements({
        element: list,
        canDrop: ({ source }) => isTabDragData(source.data),
        getData: () => data,
      }),
      autoScrollForElements({ element: list }),
    )
  }, [group.id])

  return (
    <div
      data-tabstrip={group.id}
      className="flex h-9 shrink-0 items-stretch border-b border-chrome-border bg-chrome print:hidden"
    >
      <div
        ref={listRef}
        role="tablist"
        className="flex min-w-0 flex-1 items-stretch overflow-x-auto"
      >
        {group.entries.map((entry, index) => (
          <Tab
            key={entry.key}
            groupId={group.id}
            entry={entry}
            index={index}
            active={entry.key === group.activeKey}
            focused={focused}
            onlyTab={group.entries.length === 1}
            soleGroup={soleGroup}
          />
        ))}
      </div>
      {trailing && <div className="ml-auto flex shrink-0 items-center px-1">{trailing}</div>}
    </div>
  )
}
