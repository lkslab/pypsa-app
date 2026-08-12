import { useEffect, useRef } from "react"
import { FileText, Map as MapIcon, PanelLeft, PanelRight, Table2, X, type LucideIcon } from "lucide-react"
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
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useNetwork, useReport } from "@/lib/api/queries"
import { ReportsMenu } from "@/features/reports/ReportsMenu"
import { useWorkspacePanels, type WorkspacePanel } from "@/features/workspace/panels"
import { requestCloseOthers, requestCloseTab } from "@/stores/close-guard"
import {
  activeEntry,
  useTabStore,
  type TabDescriptor,
  type TabEntry,
  type TabGroup,
  type WorkspaceView,
} from "@/stores/tabs"
import { cn } from "@/lib/utils"

const VIEWS: { id: WorkspaceView; label: string; icon: LucideIcon }[] = [
  { id: "map", label: "Map", icon: MapIcon },
  { id: "tables", label: "Tables", icon: Table2 },
]

const ICONS: Record<TabDescriptor["kind"], LucideIcon> = {
  network: PypsaIcon,
  report: FileText,
}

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

function Title({ desc }: { desc: TabDescriptor }) {
  return desc.kind === "network" ? (
    <NetworkName networkId={desc.networkId} />
  ) : (
    <ReportName reportId={desc.reportId} />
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
  const Icon = ICONS[entry.desc.kind]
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
              "group relative flex h-full max-w-52 shrink-0 cursor-pointer select-none items-center gap-1.5 border-r border-chrome-border px-3 text-[13px]",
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
          <Icon className="size-3.5 shrink-0 opacity-60" />
          <span className="truncate">
            <Title desc={entry.desc} />
          </span>
          <button
            aria-label="Close tab"
            onClick={(e) => {
              e.stopPropagation()
              closeTab()
            }}
            className={cn(
              "ml-1 rounded-sm p-0.5 hover:bg-black/10 dark:hover:bg-white/15",
              active ? "opacity-60 hover:opacity-100" : "opacity-0 group-hover:opacity-60 hover:!opacity-100",
            )}
          >
            <X className="size-3.5" />
          </button>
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

/**
 * The network editor's view switcher, right-aligned in the tab bar like VS Code's
 * editor actions. Styled as a segmented control so it reads as "which view", not
 * as three unrelated buttons.
 */
function ViewSwitcher({ groupId, entry }: { groupId: string; entry: TabEntry }) {
  const view = (entry.state.view as WorkspaceView) ?? "map"

  return (
    <div
      role="tablist"
      aria-label="Network view"
      className="my-1 mr-2 flex shrink-0 items-center gap-0.5 rounded-md bg-surface-low p-0.5"
    >
      {VIEWS.map((v) => (
        <Tooltip key={v.id}>
          <TooltipTrigger
            render={
              <button
                role="tab"
                aria-label={v.label}
                aria-selected={view === v.id}
                onClick={() => useTabStore.getState().setTabState(groupId, entry.key, { view: v.id })}
                className={cn(
                  "flex h-6 items-center gap-1.5 rounded-sm px-2 text-[12px] transition-colors",
                  view === v.id
                    ? "bg-editor text-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
              />
            }
          >
            <v.icon className="size-3.5" />
            <span className="hidden lg:inline">{v.label}</span>
          </TooltipTrigger>
          <TooltipContent side="bottom" className="lg:hidden">
            {v.label}
          </TooltipContent>
        </Tooltip>
      ))}
    </div>
  )
}

/** Toggle for one of the workspace side panels, at the strip's right edge. */
function PanelToggle({ panel, icon: Icon, label }: { panel: WorkspacePanel; icon: LucideIcon; label: string }) {
  const open = useWorkspacePanels((s) => s[panel])
  const togglePanel = useWorkspacePanels((s) => s.togglePanel)
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <button
            aria-label={label}
            aria-pressed={open}
            onClick={() => togglePanel(panel)}
            className={cn(
              "flex size-7 items-center justify-center self-center rounded-sm hover:bg-list-item-hover",
              open ? "text-foreground" : "text-muted-foreground",
            )}
          />
        }
      >
        <Icon className="size-4" />
      </TooltipTrigger>
      <TooltipContent side="bottom">{label}</TooltipContent>
    </Tooltip>
  )
}

export function TabStrip({ group }: { group: TabGroup }) {
  const active = activeEntry(group)
  const focused = useTabStore((s) => s.focusedGroupId === group.id)
  const soleGroup = useTabStore((s) => s.groups.length === 1)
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
    <div data-tabstrip={group.id} className="flex h-[35px] shrink-0 items-stretch border-b border-chrome-border bg-chrome print:hidden">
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
      {active?.desc.kind === "network" && (
        <>
          <ReportsMenu networkId={active.desc.networkId} />
          <ViewSwitcher groupId={group.id} entry={active} />
        </>
      )}
      <div className="mr-1 flex items-stretch gap-0.5">
        <PanelToggle panel="outline" icon={PanelLeft} label="Toggle outline" />
        <PanelToggle panel="inspector" icon={PanelRight} label="Toggle inspector" />
      </div>
    </div>
  )
}
