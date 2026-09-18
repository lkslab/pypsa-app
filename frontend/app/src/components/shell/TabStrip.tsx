import { useEffect, useRef } from "react"
import { BookOpen, ChartColumn, FileCode2, FileText, FolderOpen, GitCompareArrows, Play, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { PypsaIcon } from "@/components/PypsaIcon"
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/components/ui/context-menu"
import { combine } from "@atlaskit/pragmatic-drag-and-drop/combine"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { autoScrollForElements } from "@atlaskit/pragmatic-drag-and-drop-auto-scroll/element"
import { isTabDragData, type TabDragData, type TailDropData } from "./use-tab-drop"
import { useEdgeDraggable } from "./use-edge-drag"
import { useNetwork, useReport, useRun } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { ReportsMenu } from "@/features/reports"
import { RunStatusDot } from "@/components/run-status"
import { basename, formatDate } from "@/lib/format"
import { runLabel } from "@/lib/run-label"
import { requestCloseOthers, requestCloseTab } from "@/stores/close-guard"
import {
  activeEntry,
  focusedGroupIdOf,
  groupsOf,
  useTabStore,
  type TabDescriptor,
  type TabEntry,
  type TabGroup,
} from "@/stores/tabs"
import { cn } from "@/lib/utils"
import { knowledgeTitle } from "@/features/assistant"

function NetworkName({ networkId }: { networkId: string }) {
  // Reads the detail cache when it is warm and fetches when it is not. The list
  // cache is no substitute: it holds the newest 100, so a restored tab older than
  // that had no name to show until it was activated.
  const { data: network } = useNetwork(networkId)
  return <>{network ? network.name || network.filename : "…"}</>
}

function ReportName({ reportId }: { reportId: string }) {
  const { data: report } = useReport(reportId)
  return <>{report ? report.name : "…"}</>
}

/** The run tab's icon and name, a status dot once loaded, a muted glyph before. */
function RunLabel({ runId }: { runId: string }) {
  const { runsEnabled } = useAuth()
  const { data: run } = useRun(runsEnabled ? runId : undefined)
  return (
    <>
      {run ? (
        <RunStatusDot status={run.status} className="shrink-0" />
      ) : (
        <Play className="size-3.5 shrink-0 text-muted-foreground opacity-60" />
      )}
      <span
        className="truncate"
        title={run ? (run.started_at ? `Started ${formatDate(run.started_at)}` : "Not started") : undefined}
      >
        {run ? runLabel(run.configfile, run.workflow) : "…"}
      </span>
    </>
  )
}

/** A tab's icon and name, one shape per descriptor kind. */
function TabLabel({ desc }: { desc: TabDescriptor }) {
  if (desc.kind === "network")
    return (
      <>
        <PypsaIcon className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate">
          <NetworkName networkId={desc.networkId} />
        </span>
      </>
    )
  if (desc.kind === "report")
    return (
      <>
        <FileText className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate">
          <ReportName reportId={desc.reportId} />
        </span>
      </>
    )
  if (desc.kind === "run") return <RunLabel runId={desc.runId} />
  if (desc.kind === "file")
    return (
      <>
        <FileCode2 className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate">{basename(desc.path)}</span>
      </>
    )
  if (desc.kind === "context")
    return (
      <>
        <FolderOpen className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate">Context</span>
      </>
    )
  if (desc.kind === "figures")
    return (
      <>
        <ChartColumn className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate">Figures</span>
      </>
    )
  if (desc.kind === "knowledge")
    return (
      <>
        <BookOpen className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate">{knowledgeTitle(desc.path)}</span>
      </>
    )
  return (
    <>
      <GitCompareArrows className="size-3.5 shrink-0 opacity-60" />
      <span className="truncate">Changes</span>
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

  const closeTab = () => requestCloseTab(groupId, entry.key)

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
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault()
                activate(groupId, entry.key)
              } else if (e.key === "Delete") {
                closeTab()
              }
            }}
            onAuxClick={(e) => {
              if (e.button === 1) closeTab()
            }}
            className={cn(
              "group relative flex h-full max-w-52 shrink-0 cursor-pointer select-none items-center gap-1.5 border-r border-chrome-border px-3 text-panel",
              active
                ? focused
                  ? "bg-editor text-foreground shadow-[inset_0_1px_0_0_var(--primary)]"
                  : "bg-editor text-muted-foreground"
                : "bg-chrome text-muted-foreground hover:text-foreground",
              dragging && "opacity-40",
            )}
          />
        }
      >
          {closestEdge && (
            <span
              className={cn(
                "pointer-events-none absolute inset-y-0 z-10 w-0.5 bg-primary",
                closestEdge === "left" ? "-left-px" : "-right-px",
              )}
            />
          )}
          <TabLabel desc={entry.desc} />
          <IconButton
            label="Close tab"
            size="icon-xs"
            onClick={(e) => {
              e.stopPropagation()
              closeTab()
            }}
            className={cn(
              "ml-1",
              active ? "opacity-60 hover:opacity-100" : "opacity-0 group-hover:opacity-60 hover:!opacity-100",
            )}
          >
            <X className="size-3.5" />
          </IconButton>
      </ContextMenuTrigger>
      <ContextMenuContent>
        <ContextMenuItem onClick={closeTab}>Close</ContextMenuItem>
        <ContextMenuItem onClick={() => requestCloseOthers(groupId, entry.key)} disabled={onlyTab}>
          Close Others
        </ContextMenuItem>
        <ContextMenuSeparator />
        <ContextMenuItem onClick={() => splitRight(groupId, entry.key)}>Split Right</ContextMenuItem>
        {/* Moving the sole group's only tab out would just recreate the same layout. */}
        <ContextMenuItem onClick={() => moveToOtherGroup(groupId, entry.key)} disabled={onlyTab && soleGroup}>
          Move to Other Group
        </ContextMenuItem>
      </ContextMenuContent>
    </ContextMenu>
  )
}

export function TabStrip({ group }: { group: TabGroup }) {
  const active = activeEntry(group)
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
    <div data-tabstrip={group.id} className="flex h-9 shrink-0 items-stretch border-b border-chrome-border bg-chrome print:hidden">
      <div ref={listRef} role="tablist" className="flex min-w-0 flex-1 items-stretch overflow-x-auto">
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
      {active?.desc.kind === "network" && <ReportsMenu networkId={active.desc.networkId} />}
    </div>
  )
}
