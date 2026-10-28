import { useEffect, useRef } from "react"
import { BookOpen, CalendarClock, ChartLine, FileCode2, FileText, FolderOpen, Play, X } from "lucide-react"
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
import { useBoardWatch, useProjectNetwork, useReport, useRun } from "@/lib/api/queries"
import { unseenSectionsOf, useUnseenStore } from "@/stores/unseen"
import { scopeKey, scopeTab, type BoardScope } from "@/lib/board-scope"
import { UnseenDot } from "@/components/unseen-dot"
import { basename } from "@/lib/format"
import { runLabel } from "@/lib/run-label"
import { runStatusLabel } from "@/lib/run-status"
import { RunStatusDot } from "@/components/run-status"
import { requestCloseOthers, requestCloseTab } from "@/stores/close-guard"
import {
  focusedGroupIdOf,
  groupsOf,
  tabKey,
  useTabStore,
  type TabDescriptor,
  type TabEntry,
  type TabGroup,
} from "@/stores/tabs"
import { cn } from "@/lib/utils"
import { knowledgeTitle } from "@/features/assistant"
import { networkFileName } from "@/lib/network-path"

function NetworkName({ path }: { path: string }) {
  const projectId = useTabStore((s) => s.activeProjectId) ?? undefined
  // The path itself names the tab until the listing says better, so a restored
  // tab never flashes a placeholder.
  const network = useProjectNetwork(projectId, path)
  return <>{network?.name || networkFileName(path)}</>
}

/** Watches one board for new entries while its tab is mounted; the unseen store does the rest. */
function BoardWatch({ scope }: { scope: BoardScope }) {
  const projectId = useTabStore((s) => s.activeProjectId) ?? undefined
  useBoardWatch(projectId, scope)
  return null
}

/** The dot's label per section, what a glow alone would not carry. */
const NEWS_LABEL: Record<string, string> = { results: "New results", inputs: "New inputs" }

/**
 * The news of a tab whose boards gained a figure while they were off screen:
 * a network's Results, a run's Inputs and Results (its comparisons), a
 * planned run's Inputs (lkslab/pypsa-app#495, #496). The tab itself glows
 * (`Tab` reads the same flag); this adds one dot per unseen section. Mounting
 * the tab watches each of its boards; a board clears its section when it is
 * looked at. Every scope lives on this one tab.
 */
function BoardNews({ scopes }: { scopes: readonly BoardScope[] }) {
  const key = tabKey(scopeTab(scopes[0]))
  const unseen = useUnseenStore((s) => unseenSectionsOf(s, key))
  return (
    <>
      {scopes.map((scope) => (
        <BoardWatch key={scopeKey(scope)} scope={scope} />
      ))}
      {Object.keys(unseen)
        .sort()
        .map((section) => (
          <UnseenDot key={section} label={NEWS_LABEL[section] ?? `New ${section}`} />
        ))}
    </>
  )
}

function ReportName({ reportId }: { reportId: string }) {
  const { data: report } = useReport(reportId)
  return <>{report ? report.name : "…"}</>
}

function RunName({ runId }: { runId: string }) {
  const { data: run } = useRun(runId)
  return <>{run ? runLabel(run.configfile, run.workflow) : "…"}</>
}

/** Appends the backend's status reason, when there is one, to the dot's own label. */
function RunStatusGlyph({ runId }: { runId: string }) {
  const { data: run } = useRun(runId)
  if (!run) return null
  const label = runStatusLabel(run.status, run.cancelling)
  const title = run.status_reason ? `${label}: ${run.status_reason}` : label
  return <RunStatusDot status={run.status} cancelling={run.cancelling} title={title} className="size-3" />
}

/** A tab's icon and name, one shape per descriptor kind. */
function TabLabel({ desc }: { desc: TabDescriptor }) {
  if (desc.kind === "network")
    return (
      <>
        <PypsaIcon className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate">
          <NetworkName path={desc.path} />
        </span>
        <BoardNews scopes={[{ kind: "network", id: desc.path }]} />
      </>
    )
  if (desc.kind === "run")
    return (
      <>
        <Play className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate">
          <RunName runId={desc.runId} />
        </span>
        <RunStatusGlyph runId={desc.runId} />
        <BoardNews
          scopes={[
            { kind: "run", id: desc.runId },
            { kind: "compare", id: desc.runId },
          ]}
        />
      </>
    )
  if (desc.kind === "planned")
    return (
      <>
        <CalendarClock className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate">Planned run</span>
        <BoardNews scopes={[{ kind: "planned", id: desc.sessionId }]} />
      </>
    )
  if (desc.kind === "file")
    return (
      <>
        <FileCode2 className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate" title={desc.path}>
          {basename(desc.path)}
        </span>
      </>
    )
  if (desc.kind === "context")
    return (
      <>
        <FolderOpen className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate">Context</span>
      </>
    )
  if (desc.kind === "ranking")
    return (
      <>
        <ChartLine className="size-3.5 shrink-0 opacity-60" />
        <span className="truncate">Figure ranking</span>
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
      <FileText className="size-3.5 shrink-0 opacity-60" />
      <span className="truncate">
        <ReportName reportId={desc.reportId} />
      </span>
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
  // Something new on this tab's board, unseen: the tab glows until it is looked at.
  const unseen = useUnseenStore((s) => !!s.keys[entry.key])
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
                  ? "bg-editor text-foreground"
                  : "bg-editor text-muted-foreground"
                : "bg-chrome text-muted-foreground hover:text-foreground",
              // One box-shadow at a time: the glow outranks the active rule.
              unseen ? "text-warning shadow-tab-new" : active && focused && "shadow-tab-active",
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
          <span className={cn("ml-1 flex", !active && "opacity-0 group-hover:opacity-100")}>
            <IconButton
              label="Close tab"
              size="icon-xs"
              onClick={(e) => {
                e.stopPropagation()
                closeTab()
              }}
            >
              <X className="size-3.5" />
            </IconButton>
          </span>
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
    </div>
  )
}
