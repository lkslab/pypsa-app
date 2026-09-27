/**
 * The current project's explorer. A filter box with a sort menu beside it,
 * then three foldable categories, Networks, Reports and Runs, all uncapped. A
 * query narrows them at once with matches highlighted. Runs reads the runs list
 * rather than the project contents, so status follows the runs polling.
 * Renders nothing off a project route or while the sidebar is collapsed.
 */
import { useEffect, useRef, useState, type ReactNode } from "react"
import {
  ArrowUpDown,
  Ban,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  FileText,
  Pencil,
  Plus,
  Trash2,
} from "lucide-react"
import { matchPath, useLocation } from "react-router"
import { IconButton } from "@/components/icon-button"
import { EmptyList, Row } from "@/components/list-rows"
import { DateTime } from "@/components/date-time"
import { RunStatusDot } from "@/components/run-status"
import { PypsaIcon } from "@/components/PypsaIcon"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group"
import { Badge } from "@/components/ui/badge"
import { Kbd } from "@/components/ui/kbd"
import { Spinner } from "@/components/ui/spinner"
import {
  createProjectReport,
  isTerminalRun,
  useActiveRunCount,
  usePendingImports,
  useProject,
  useProjectContents,
  useProjectRuns,
} from "@/lib/api/queries"
import { isTypingTarget } from "@/lib/keys"
import { useOpenInProject } from "@/lib/open"
import { canEdit } from "@/lib/roles"
import { runLabel } from "@/lib/run-label"
import { useAuth } from "@/stores/auth"
import { activeEntry, focusedGroup, openTab, tabKey, useTabStore, type TabDescriptor } from "@/stores/tabs"
import { showDialog } from "@/stores/dialogs"
import { EXPLORER_SORT_LABEL, EXPLORER_SORTS, useWorkspaceLayout, type ExplorerSort } from "@/stores/workspace-layout"
import { matchRanges, sortItems } from "./explorer-filter"
import { ExplorerRow, type RowMenuItem } from "./ExplorerRow"
import { Highlight } from "./Highlight"

/**
 * A foldable explorer category. The heading toggles the fold, shared across
 * projects via the layout store. The item count sits outside the heading
 * button, always visible, so the button's accessible name stays the bare
 * title. `forceFolded` renders folded (a zero-match filter) without touching
 * the stored fold. `badge` sits after the count, `action` is an optional hover
 * control next to the heading that never toggles the fold.
 */
function Category({
  title,
  count,
  forceFolded,
  badge,
  action,
  children,
}: {
  title: string
  count: number
  forceFolded?: boolean
  badge?: ReactNode
  action?: ReactNode
  children: ReactNode
}) {
  const storeFolded = useWorkspaceLayout((s) => s.foldedCategories.includes(title))
  const toggle = useWorkspaceLayout((s) => s.toggleCategory)
  const folded = forceFolded || storeFolded
  const headingId = `explorer-category-${title}`
  return (
    <div className="flex flex-col" role="group" aria-labelledby={headingId}>
      <div className="group/category flex h-6 shrink-0 items-center gap-1 px-2">
        <button
          id={headingId}
          type="button"
          aria-expanded={!folded}
          // A zero-match filter renders folded without touching the stored fold
          // (forceFolded); a click here must not silently flip that stored
          // value, since visually nothing changed - it would only surface once
          // the filter clears.
          onClick={() => {
            if (!forceFolded) toggle(title)
          }}
          className="flex flex-1 items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          {folded ? <ChevronRight className="size-3" /> : <ChevronDown className="size-3" />}
          <span>{title}</span>
        </button>
        <span className="text-xs font-normal tabular-nums text-muted-foreground opacity-70">{count}</span>
        {badge}
        {action}
      </div>
      {!folded && children}
    </div>
  )
}

/** A category heading's hover-revealed action, e.g. Import network or New report. */
function CategoryAction({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      aria-label={label}
      onClick={onClick}
      className="flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground opacity-0 hover:bg-list-item-hover hover:text-foreground focus-visible:opacity-100 group-hover/category:opacity-100"
    >
      <Plus className="size-3.5" />
    </button>
  )
}

/** The project's active-run count, red when its latest run failed, on the Runs heading. */
function RunsBadge({ projectId }: { projectId: string }) {
  const { runsEnabled } = useAuth()
  const runs = useActiveRunCount({ enabled: runsEnabled, projectId })
  if (runs.active === 0 && !runs.failed) return null
  const label = `${runs.active} active run(s)${runs.failed ? ", latest run failed" : ""}`
  return (
    <Badge role="status" aria-label={label} size="sm" variant={runs.failed ? "destructive" : "default"}>
      {runs.active || <CircleAlert aria-hidden />}
    </Badge>
  )
}

const deleteItem = (onSelect: () => void): RowMenuItem => ({
  label: "Delete",
  icon: Trash2,
  destructive: true,
  onSelect,
})

/** A run row's actions: Cancel run while it is live, then Delete. */
const runMenu = (id: string, status: string, label: string): RowMenuItem[] => [
  ...(isTerminalRun(status)
    ? []
    : [{ label: "Cancel run", icon: Ban, onSelect: () => showDialog({ kind: "cancelRun", id, label }) }]),
  deleteItem(() => showDialog({ kind: "deleteRun", id, label })),
]

export function SidebarExplorer({ expanded }: { expanded: boolean }) {
  const { pathname } = useLocation()
  const projectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId
  const { data } = useProjectContents(projectId)
  const { data: project } = useProject(projectId)
  const pending = usePendingImports(projectId)
  const { runsEnabled } = useAuth()
  const runsQuery = useProjectRuns(projectId, runsEnabled)
  const open = useOpenInProject(projectId)
  const activeKey = useTabStore((s) => activeEntry(focusedGroup(s))?.key)
  const explorerSort = useWorkspaceLayout((s) => s.explorerSort)
  const setExplorerSort = useWorkspaceLayout((s) => s.setExplorerSort)

  const [query, setQuery] = useState("")
  const filterRef = useRef<HTMLInputElement>(null)

  // The query is component state, never persisted, and starts fresh on every project.
  useEffect(() => {
    setQuery("")
  }, [projectId])

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey || isTypingTarget(e.target)) return
      e.preventDefault()
      filterRef.current?.focus()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  if (!expanded || !projectId) return null

  const trimmedQuery = query.trim()
  const filtering = trimmedQuery !== ""

  const networks = data?.networks ?? []
  const reports = data?.reports ?? []

  const sortedNetworks = sortItems(networks, explorerSort, { label: (n) => n.name ?? n.id, createdAt: (n) => n.created_at })
  const sortedReports = sortItems(reports, explorerSort, {
    label: (r) => r.name,
    createdAt: (r) => r.created_at,
    modifiedAt: (r) => r.updated_at,
  })

  const shownPending = filtering ? pending.filter((p) => matchRanges(p.label, trimmedQuery).length > 0) : pending
  const shownNetworks = filtering
    ? sortedNetworks.filter((n) => matchRanges(n.name ?? n.id, trimmedQuery).length > 0)
    : sortedNetworks
  const shownReports = filtering ? sortedReports.filter((r) => matchRanges(r.name, trimmedQuery).length > 0) : sortedReports

  // Already newest first from the API, and kept that way whatever the sort.
  const runs = (runsQuery.data?.data ?? []).map((r) => ({ run: r, label: runLabel(r.configfile, r.workflow) }))
  const shownRuns = filtering ? runs.filter((r) => matchRanges(r.label, trimmedQuery).length > 0) : runs

  const networksCount = shownPending.length + shownNetworks.length
  const reportsCount = shownReports.length
  const runsCount = shownRuns.length

  const editable = !!project && canEdit(project.effective_role)

  return (
    <div className="flex flex-col">
      <div className="flex items-center gap-1 px-2 py-1">
        <InputGroup className="h-7">
          <InputGroupInput
            ref={filterRef}
            aria-label="Filter project"
            placeholder="Filter project"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== "Escape") return
              setQuery("")
              e.currentTarget.blur()
            }}
            className="text-xs"
          />
          <InputGroupAddon align="inline-end">
            <Kbd>/</Kbd>
          </InputGroupAddon>
        </InputGroup>
        <DropdownMenu>
          <DropdownMenuTrigger render={<IconButton label="Sort" variant="ghost" size="icon-xs" />}>
            <ArrowUpDown className="size-3.5" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="min-w-48">
            <DropdownMenuRadioGroup value={explorerSort} onValueChange={(v) => setExplorerSort(v as ExplorerSort)}>
              <DropdownMenuLabel>Sort by</DropdownMenuLabel>
              {EXPLORER_SORTS.map((sort) => (
                <DropdownMenuRadioItem key={sort} value={sort}>
                  {EXPLORER_SORT_LABEL[sort]}
                </DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      <Category
        title="Networks"
        count={networksCount}
        forceFolded={filtering && networksCount === 0}
        action={
          editable && (
            <CategoryAction
              label="Import network"
              onClick={() => showDialog({ kind: "uploadNetwork", projectId })}
            />
          )
        }
      >
        {shownPending.map((p) => (
          <Row
            key={p.key}
            disabled
            icon={<Spinner delay={0} className="size-3.5" />}
            label={<Highlight text={p.label} query={trimmedQuery} />}
            subtitle="Importing…"
            title={p.label}
          />
        ))}
        {shownNetworks.map((n) => {
          const desc: TabDescriptor = { kind: "network", networkId: n.id }
          const key = tabKey(desc)
          const label = n.name ?? n.id
          return (
            <ExplorerRow
              key={key}
              active={key === activeKey}
              onClick={() => open(desc)}
              menu={
                editable
                  ? [
                      {
                        label: "Rename",
                        icon: Pencil,
                        onSelect: () => showDialog({ kind: "renameNetwork", id: n.id, name: n.name ?? null }),
                      },
                      deleteItem(() => showDialog({ kind: "deleteNetwork", id: n.id, label })),
                    ]
                  : undefined
              }
              icon={<PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />}
              label={<Highlight text={label} query={trimmedQuery} />}
              title={label}
            />
          )
        })}
      </Category>

      <Category
        title="Reports"
        count={reportsCount}
        forceFolded={filtering && reportsCount === 0}
        action={
          editable && (
            <CategoryAction
              label="New report"
              onClick={() => {
                void createProjectReport(projectId).then((report) => {
                  if (report) open({ kind: "report", reportId: report.id })
                })
              }}
            />
          )
        }
      >
        {shownReports.map((r) => {
          const desc: TabDescriptor = { kind: "report", reportId: r.id }
          const key = tabKey(desc)
          return (
            <ExplorerRow
              key={key}
              active={key === activeKey}
              onClick={() => open(desc)}
              menu={
                editable
                  ? [deleteItem(() => showDialog({ kind: "deleteReport", id: r.id, label: r.name }))]
                  : undefined
              }
              icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
              label={<Highlight text={r.name} query={trimmedQuery} />}
              title={r.name}
            />
          )
        })}
      </Category>

      {runsEnabled && (
        <Category
          title="Runs"
          count={runsCount}
          forceFolded={filtering && runsCount === 0}
          badge={<RunsBadge projectId={projectId} />}
        >
          {runsQuery.isError ? (
            <EmptyList>Could not load runs.</EmptyList>
          ) : runsQuery.isSuccess && runs.length === 0 ? (
            <EmptyList>The assistant starts runs.</EmptyList>
          ) : (
            shownRuns.map(({ run, label }) => {
              const desc: TabDescriptor = { kind: "run", runId: run.id }
              const key = tabKey(desc)
              return (
                <ExplorerRow
                  key={key}
                  active={key === activeKey}
                  // The list is this project's own runs, so no membership check.
                  onClick={() => openTab(desc)}
                  menu={editable ? runMenu(run.id, run.status, label) : undefined}
                  icon={<RunStatusDot status={run.status} />}
                  label={<Highlight text={label} query={trimmedQuery} />}
                  title={label}
                  trailing={
                    <span className="text-2xs text-muted-foreground">
                      <DateTime value={run.created_at} />
                    </span>
                  }
                />
              )
            })
          )}
        </Category>
      )}
    </div>
  )
}
