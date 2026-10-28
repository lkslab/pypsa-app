/**
 * The current project's explorer: three foldable categories, Reports,
 * Networks and Runs, all uncapped and listed in API order (newest created
 * first). Networks groups a run's records under the run (newest open, older
 * runs folded to one row), so a study resubmitted several times reads as its
 * latest scenarios rather than every record every run produced. Runs reads
 * the runs list rather than the project contents, so status follows the runs
 * polling. Renders nothing off a project route or while the sidebar is
 * collapsed.
 */
import { Fragment, useEffect, useMemo, useState, type ReactNode } from "react"
import {
  Ban,
  CalendarClock,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  Ellipsis,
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
import { UnseenDot } from "@/components/unseen-dot"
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
import { useUnseenStore } from "@/stores/unseen"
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

/** The networks one run produced, in listing order. */
interface RunGroup {
  runId: string
  label: string
  rows: NetworkEntry[]
}

/**
 * Entries split into the ones no run produced (`loose`, in folder order) and
 * one group per run, in the runs list's order (newest first); a run the list
 * does not know, because it is still loading or the run is gone, trails under
 * a label from its id.
 */
function groupByRun(entries: NetworkEntry[], runs: { run: { id: string }; label: string }[]) {
  const byRun = new Map<string, NetworkEntry[]>()
  for (const n of entries) {
    if (!n.run_id) continue
    const rows = byRun.get(n.run_id) ?? []
    rows.push(n)
    byRun.set(n.run_id, rows)
  }
  const groups: RunGroup[] = []
  for (const { run, label } of runs) {
    const rows = byRun.get(run.id)
    if (rows) {
      groups.push({ runId: run.id, label, rows })
      byRun.delete(run.id)
    }
  }
  for (const [runId, rows] of byRun) groups.push({ runId, label: `Run ${runId.slice(0, 8)}`, rows })
  return { loose: orderNetworks(entries.filter((n) => !n.run_id)), groups }
}

/**
 * A run group's rows in reading order: the scenario networks (and any row of
 * unknown role) first, then the intermediates, which fold under "N more"
 * while the run has scenario rows to lead with.
 */
function splitRunRows(rows: NetworkEntry[]) {
  const leading = rows.filter((n) => n.role !== "intermediate")
  const folded = leading.length > 0 ? rows.filter((n) => n.role === "intermediate") : []
  return { leading: folded.length > 0 ? leading : rows, folded }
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
  // Tabs with figures not looked at yet (lkslab/pypsa-app#495): their rows carry the dot
  // until the board is looked at; opening the row leaves it, only the board's mount clears.
  const unseenKeys = useUnseenStore((s) => s.keys)
  const activeDesc = useTabStore((s) => activeEntry(focusedGroup(s))?.desc)
  const [hovered, setHovered] = useState<LinkRef | null>(null)
  const [focused, setFocused] = useState<LinkRef | null>(null)
  // Run groups the user folded or unfolded, by run id; unset means the newest run is open, the rest folded.
  const [openRuns, setOpenRuns] = useState<Record<string, boolean>>({})
  // Runs whose "N more" intermediates are shown.
  const [moreShown, setMoreShown] = useState<Record<string, boolean>>({})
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

  const networks = networksQuery.data?.data ?? []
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

  // Pinned networks float above every group; the rest split into the loose
  // records (no run) and one group per run.
  const pinnedNetworks = pinnedSet("network")
  const pinnedNetworkRows = networks.filter((n) => pinnedNetworks.has(n.path))
  // Run groups wait for the runs list (their labels and order), so a run never flashes
  // under an id label; with runs disabled or the list failed they go by id.
  const runsSettled = !runsEnabled || !!runsQuery.data || runsQuery.isError
  const { loose, groups: runGroups } = groupByRun(
    networks.filter((n) => !pinnedNetworks.has(n.path)),
    runs,
  )
  const groups = runsSettled ? runGroups : []
  // Over loose rows only: a pinned row carries no heading, so the folder's first unpinned row must.
  const firstOfFolder = new Map<string, string>()
  for (const n of loose) if (!firstOfFolder.has(networkFolder(n.path))) firstOfFolder.set(networkFolder(n.path), n.path)
  const newestRun = groups[0]?.runId
  const runOpen = (runId: string) => openRuns[runId] ?? runId === newestRun

  const editable = !!project && canEdit(project.effective_role)

  /** One network's row, with a folder heading over the first loose row of each folder. */
  const networkRow = (n: NetworkEntry, pin: ReturnType<typeof pinProps>, indent = false) => {
    const desc: TabDescriptor = { kind: "network", path: n.path }
    const key = tabKey(desc)
    const folder = networkFolder(n.path)
    // Headings go only on loose unpinned rows: pinned rows float above every group, a run's rows sit under the run.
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
    const className = indent ? "pl-8" : undefined
    const row =
      n.state === "ready" ? (
        <ExplorerRow
          key={key}
          {...linkProps({ kind: "network", id: n.path })}
          {...pin}
          active={key === activeKey}
          onClick={() => open(desc)}
          menu={menu}
          className={className}
          icon={<PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />}
          label={n.name}
          title={n.name}
          trailing={unseenKeys[key] && <UnseenDot label="New results" />}
        />
      ) : (
        <ExplorerRow
          key={key}
          disabled
          menu={n.state === "failed" ? menu : undefined}
          className={className}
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
  }

  /** A run's group: its header row folds the group; open, the scenario rows lead and the intermediates sit under "N more". */
  const runGroup = (g: RunGroup) => {
    const isOpen = runOpen(g.runId)
    const { leading, folded } = splitRunRows(g.rows)
    const more = folded.length > 0 && !moreShown[g.runId]
    const count = `${g.rows.length} ${g.rows.length === 1 ? "network" : "networks"}`
    return (
      <Fragment key={`run-${g.runId}`}>
        <ExplorerRow
          {...linkProps({ kind: "run", id: g.runId })}
          onClick={() => setOpenRuns((o) => ({ ...o, [g.runId]: !isOpen }))}
          ariaExpanded={isOpen}
          icon={
            isOpen ? (
              <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
            ) : (
              <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" />
            )
          }
          label={g.label}
          title={`${g.label} · ${count}`}
          trailing={
            <>
              {unseenKeys[tabKey({ kind: "run", runId: g.runId })] && <UnseenDot label="New results" />}
              <span className="text-2xs text-muted-foreground">{count}</span>
            </>
          }
        />
        {isOpen && leading.map((n) => networkRow(n, pinProps("network", n.path, false), true))}
        {isOpen && more && (
          <ExplorerRow
            key="more"
            onClick={() => setMoreShown((m) => ({ ...m, [g.runId]: true }))}
            className="pl-8 text-muted-foreground"
            icon={<Ellipsis className="size-3.5 shrink-0" />}
            label={`${folded.length} more`}
            title={`${folded.length} more ${folded.length === 1 ? "network" : "networks"} of ${g.label}`}
          />
        )}
        {isOpen && !more && folded.map((n) => networkRow(n, pinProps("network", n.path, false), true))}
      </Fragment>
    )
  }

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
          [
            ...pinnedNetworkRows.map((n) => networkRow(n, pinProps("network", n.path, true))),
            pinnedNetworkRows.length > 0 && (loose.length > 0 || groups.length > 0) && (
              <Separator key="pinned-separator" className="my-0.5" />
            ),
            ...loose.map((n) => networkRow(n, pinProps("network", n.path, false))),
            ...groups.map(runGroup),
          ]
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
                    <>
                      {unseenKeys[key] && <UnseenDot label="New results" />}
                      <span className="text-2xs text-muted-foreground">
                        <DateTime value={run.created_at} />
                      </span>
                    </>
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
