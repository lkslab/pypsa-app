/**
 * The current project's explorer: three foldable categories, Reports,
 * Networks and Runs, all uncapped and listed in API order (newest created
 * first). Runs reads the runs list rather than the project contents, so status
 * follows the runs polling. Renders nothing off a project route or while the
 * sidebar is collapsed.
 */
import { Fragment, useEffect, useMemo, useState, type ReactNode } from "react"
import {
  Ban,
  CalendarClock,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  FileText,
  NotebookText,
  Plus,
  Trash2,
} from "lucide-react"
import { matchPath, useLocation } from "react-router"
import { EmptyList } from "@/components/list-rows"
import { DateTime } from "@/components/date-time"
import { RunStatusDot } from "@/components/run-status"
import { PypsaIcon } from "@/components/PypsaIcon"
import { Badge } from "@/components/ui/badge"
import { Separator } from "@/components/ui/separator"
import { Spinner } from "@/components/ui/spinner"
import {
  createProjectReport,
  isTerminalRun,
  openProjectReport,
  useActiveRunCount,
  useProject,
  useProjectContents,
  usePlannedRun,
  useProjectNetworks,
  useProjectRuns,
} from "@/lib/api/queries"
import { networkFolder } from "@/lib/network-path"
import { useOpenInProject } from "@/lib/open"
import { canEdit } from "@/lib/roles"
import { PLANNED_STAGE_LABEL, runLabel } from "@/lib/run-label"
import type { NetworkEntry, PlannedRun } from "@/lib/api/client"
import { useAuth } from "@/stores/auth"
import { activeEntry, focusedGroup, openTab, tabKey, useTabStore, type TabDescriptor } from "@/stores/tabs"
import { showDialog } from "@/stores/dialogs"
import { useWorkspaceLayout, type LinkKind } from "@/stores/workspace-layout"
import { ExplorerRow, type RowMenuItem } from "./ExplorerRow"
import { buildLinkIndex, rowLinkState, type LinkRef, type LinkSource } from "./explorer-links"

/**
 * A foldable explorer category. The heading toggles the fold, shared across
 * projects via the layout store. The item count sits outside the heading
 * button, always visible, so the button's accessible name stays the bare
 * title. `badge` sits after the count, `action` is an optional hover control
 * next to the heading that never toggles the fold.
 */
function Category({
  title,
  count,
  badge,
  action,
  children,
}: {
  title: string
  count: number
  badge?: ReactNode
  action?: ReactNode
  children: ReactNode
}) {
  const folded = useWorkspaceLayout((s) => s.foldedCategories.includes(title))
  const toggle = useWorkspaceLayout((s) => s.toggleCategory)
  const headingId = `explorer-category-${title}`
  return (
    <div className="flex flex-col" role="group" aria-labelledby={headingId}>
      <div className="group/category flex h-6 shrink-0 items-center gap-1 px-2">
        <button
          id={headingId}
          type="button"
          aria-expanded={!folded}
          onClick={() => toggle(title)}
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

const linkRefOf = (d: TabDescriptor): LinkRef | null =>
  d.kind === "network"
    ? { kind: "network", id: d.path }
    : d.kind === "report"
      ? { kind: "report", id: d.reportId }
      : d.kind === "run"
        ? { kind: "run", id: d.runId }
        : null

const sameRef = (a: LinkRef | null, b: LinkRef) => a?.kind === b.kind && a.id === b.id

const NO_IDS: string[] = []

/** The folders workflows and uploads write networks to, listed first and in this order. */
const KNOWN_FOLDERS = ["results/networks", "resources/networks", "networks"]

/** Entries grouped by folder: the known folders first, any other alphabetically, each keeping listing order. */
function orderNetworks(entries: NetworkEntry[]): NetworkEntry[] {
  const rank = (folder: string) => {
    const i = KNOWN_FOLDERS.indexOf(folder)
    return i === -1 ? KNOWN_FOLDERS.length : i
  }
  return [...entries].sort((a, b) => {
    const fa = networkFolder(a.path)
    const fb = networkFolder(b.path)
    return rank(fa) - rank(fb) || (fa < fb ? -1 : fa > fb ? 1 : 0)
  })
}

/** The open study's planned run (lkslab/pypsa-app#496): its Inputs board, before the study submits. */
function PlannedRow({ planned, activeKey }: { planned: PlannedRun; activeKey: string | undefined }) {
  const desc: TabDescriptor = { kind: "planned", sessionId: planned.session_id }
  const key = tabKey(desc)
  return (
    <ExplorerRow
      active={key === activeKey}
      onClick={() => openTab(desc)}
      icon={<CalendarClock className="size-3.5 text-muted-foreground" />}
      label="Planned run"
      title="Planned run"
      trailing={<span className="text-2xs text-muted-foreground">{PLANNED_STAGE_LABEL[planned.stage]}</span>}
    />
  )
}

export function SidebarExplorer({ expanded }: { expanded: boolean }) {
  const { pathname } = useLocation()
  const projectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId
  const { data } = useProjectContents(projectId)
  const { data: project } = useProject(projectId)
  const networksQuery = useProjectNetworks(projectId)
  const { runsEnabled } = useAuth()
  const runsQuery = useProjectRuns(projectId, runsEnabled)
  // The open study's run before it is submitted, a fixed first row (#496).
  const plannedQuery = usePlannedRun(projectId, runsEnabled)
  const planned = plannedQuery.data?.session_id ? plannedQuery.data : null
  const open = useOpenInProject(projectId)
  const activeKey = useTabStore((s) => activeEntry(focusedGroup(s))?.key)
  const activeDesc = useTabStore((s) => activeEntry(focusedGroup(s))?.desc)
  const [hovered, setHovered] = useState<LinkRef | null>(null)
  const [focused, setFocused] = useState<LinkRef | null>(null)
  const pins = useWorkspaceLayout((s) => (projectId ? s.pins[projectId] : undefined))
  const togglePin = useWorkspaceLayout((s) => s.togglePin)
  const prunePins = useWorkspaceLayout((s) => s.prunePins)
  const linkNetworks = networksQuery.data?.data
  const linkReports = data?.reports
  const index = useMemo(() => buildLinkIndex(linkNetworks ?? [], linkReports ?? []), [linkNetworks, linkReports])

  // Prune only from a settled source, so a loading or failed query never wipes pins.
  // Runs prune only from a complete list: a truncated one hides older runs, not deletes them.
  const runsList = runsQuery.data
  const runsComplete = !!runsList && runsList.meta.total <= runsList.data.length
  useEffect(() => {
    if (!projectId || !linkNetworks) return
    prunePins(projectId, "network", new Set(linkNetworks.map((n) => n.path)))
  }, [projectId, linkNetworks, prunePins])
  useEffect(() => {
    if (!projectId || !linkReports) return
    prunePins(projectId, "report", new Set(linkReports.map((r) => r.id)))
  }, [projectId, linkReports, prunePins])
  useEffect(() => {
    if (!projectId || !runsEnabled || !runsQuery.isSuccess || !runsList || !runsComplete) return
    prunePins(projectId, "run", new Set(runsList.data.map((r) => r.id)))
  }, [projectId, runsEnabled, runsQuery.isSuccess, runsList, runsComplete, prunePins])

  if (!expanded || !projectId) return null

  const networks = orderNetworks(networksQuery.data?.data ?? [])
  // The Project report has its own fixed row, so the list leaves it out.
  const projectReportId = project?.report_id ?? null
  const reports = (data?.reports ?? []).filter((r) => r.id !== projectReportId)
  const runs = (runsQuery.data?.data ?? []).map((r) => ({ run: r, label: runLabel(r.configfile, r.workflow) }))

  // Pointer wins over keyboard focus, which wins over the active tab.
  const live = hovered ?? focused
  const activeRef = activeDesc ? linkRefOf(activeDesc) : null
  const source: LinkSource | null = live
    ? { ...live, mode: "hover" }
    : activeRef
      ? { ...activeRef, mode: "tab" }
      : null
  const linkProps = (ref: LinkRef) => ({
    link: rowLinkState(source, index, ref),
    onLinkEnter: () => setHovered(ref),
    onLinkLeave: () => setHovered((h) => (sameRef(h, ref) ? null : h)),
    onLinkFocus: () => setFocused(ref),
    onLinkBlur: () => setFocused((f) => (sameRef(f, ref) ? null : f)),
  })

  const pinnedSet = (kind: LinkKind) => new Set(pins?.[kind] ?? NO_IDS)
  const pinProps = (kind: LinkKind, id: string, pinned: boolean) => ({
    pin: { pinned, onToggle: () => togglePin(projectId, kind, id) },
  })
  const section = <T,>(
    kind: LinkKind,
    items: T[],
    idOf: (item: T) => string,
    renderRow: (item: T, pin: ReturnType<typeof pinProps>) => ReactNode,
    between: ReactNode[] = [],
  ) => {
    // Pinned items first, then the rest, each keeping the API's newest-first order.
    const pinned = pinnedSet(kind)
    const pinnedItems = items.filter((i) => pinned.has(idOf(i)))
    const rest = items.filter((i) => !pinned.has(idOf(i)))
    // One keyed list, so a pin toggle moves the row instead of remounting it under the pointer.
    return [
      ...pinnedItems.map((i) => renderRow(i, pinProps(kind, idOf(i), true))),
      pinnedItems.length > 0 && (rest.length > 0 || between.length > 0) && (
        <Separator key="pinned-separator" className="my-0.5" />
      ),
      ...between,
      ...rest.map((i) => renderRow(i, pinProps(kind, idOf(i), false))),
    ]
  }

  // Over unpinned rows only: a pinned row carries no heading, so the folder's first unpinned row must.
  const pinnedNetworks = pinnedSet("network")
  const firstOfFolder = new Map<string, string>()
  for (const n of networks.filter((n) => !pinnedNetworks.has(n.path))) if (!firstOfFolder.has(networkFolder(n.path))) firstOfFolder.set(networkFolder(n.path), n.path)

  const editable = !!project && canEdit(project.effective_role)

  return (
    // A row the pointer last entered can unmount without its own leave firing; leaving the
    // explorer always ends the hover.
    <div className="flex flex-col" onPointerLeave={() => setHovered(null)}>
      <Category
        title="Reports"
        count={reports.length}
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
        {/* The project's one report (lkslab/pypsa-app#495): a fixed first row, made on first open, never pinned or deleted here. */}
        <ExplorerRow
          key="project-report"
          {...(projectReportId ? linkProps({ kind: "report", id: projectReportId }) : {})}
          active={!!projectReportId && tabKey({ kind: "report", reportId: projectReportId }) === activeKey}
          onClick={() => void openProjectReport(projectId)}
          icon={<NotebookText className="size-3.5 shrink-0 text-muted-foreground" />}
          label="Project report"
          title="Open the project report"
        />
        {section("report", reports, (r) => r.id, (r, pin) => {
          const desc: TabDescriptor = { kind: "report", reportId: r.id }
          const key = tabKey(desc)
          return (
            <ExplorerRow
              key={key}
              {...linkProps({ kind: "report", id: r.id })}
              {...pin}
              active={key === activeKey}
              onClick={() => open(desc)}
              trailing={
                r.network_paths.length > 0 && (
                  <span aria-label={`${r.network_paths.length} networks`} className="text-2xs text-muted-foreground">
                    {r.network_paths.length}
                  </span>
                )
              }
              menu={
                editable
                  ? [deleteItem(() => showDialog({ kind: "deleteReport", id: r.id, label: r.name }))]
                  : undefined
              }
              icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
              label={r.name}
              title={r.name}
            />
          )
        })}
      </Category>

      <Category
        title="Networks"
        count={networks.length}
        action={
          editable && (
            <CategoryAction
              label="Upload network"
              onClick={() => showDialog({ kind: "uploadNetwork", projectId })}
            />
          )
        }
      >
        {networksQuery.isError ? (
          <EmptyList>Could not load networks.</EmptyList>
        ) : (
          section(
            "network",
            networks,
            (n) => n.path,
            (n, pin) => {
              const desc: TabDescriptor = { kind: "network", path: n.path }
              const key = tabKey(desc)
              const folder = networkFolder(n.path)
              // Headings go only on unpinned rows: pinned rows float above every group.
              const heading = !pin.pin.pinned && firstOfFolder.get(folder) === n.path && (
                <div
                  key={`folder-${folder}`}
                  className="truncate px-3 pt-1 font-mono text-2xs text-muted-foreground"
                  title={folder || "project root"}
                >
                  {folder || "/"}
                </div>
              )
              const deletable = editable && n.origin === "upload"
              const menu = deletable
                ? [deleteItem(() => showDialog({ kind: "deleteNetwork", projectId, path: n.path, label: n.name }))]
                : undefined
              const row =
                n.state === "ready" ? (
                  <ExplorerRow
                    key={key}
                    {...linkProps({ kind: "network", id: n.path })}
                    {...pin}
                    active={key === activeKey}
                    onClick={() => open(desc)}
                    menu={menu}
                    icon={<PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />}
                    label={n.name}
                    title={n.name}
                  />
                ) : (
                  <ExplorerRow
                    key={key}
                    disabled
                    menu={n.state === "failed" ? menu : undefined}
                    icon={
                      n.state === "converting" ? (
                        <Spinner delay={0} className="size-3.5" />
                      ) : (
                        <CircleAlert className="size-3.5 shrink-0 text-destructive" />
                      )
                    }
                    label={n.name}
                    subtitle={n.state === "converting" ? "Converting…" : (n.error ?? "Conversion failed")}
                    title={n.state === "failed" ? (n.error ?? n.path) : n.path}
                  />
                )
              return (
                <Fragment key={key}>
                  {heading}
                  {row}
                </Fragment>
              )
            },
          )
        )}
      </Category>

      {runsEnabled && (
        <Category
          title="Runs"
          count={runs.length + (planned ? 1 : 0)}
            badge={<RunsBadge projectId={projectId} />}
        >
          {runsQuery.isError ? (
            <EmptyList>Could not load runs.</EmptyList>
          ) : runsQuery.isSuccess && runs.length === 0 && !planned ? (
            <EmptyList>The assistant starts runs.</EmptyList>
          ) : (
            [
              planned && <PlannedRow key="planned" planned={planned} activeKey={activeKey} />,
              ...section("run", runs, ({ run }) => run.id, ({ run, label }, pin) => {
              const desc: TabDescriptor = { kind: "run", runId: run.id }
              const key = tabKey(desc)
              return (
                <ExplorerRow
                  key={key}
                  {...linkProps({ kind: "run", id: run.id })}
                  {...pin}
                  active={key === activeKey}
                  // The list is this project's own runs, so no membership check.
                  onClick={() => openTab(desc)}
                  menu={editable ? runMenu(run.id, run.status, label) : undefined}
                  icon={<RunStatusDot status={run.status} cancelling={run.cancelling} />}
                  label={label}
                  title={label}
                  trailing={
                    <span className="text-2xs text-muted-foreground">
                      <DateTime value={run.created_at} />
                    </span>
                  }
                />
              )
              }),
            ]
          )}
        </Category>
      )}
    </div>
  )
}
