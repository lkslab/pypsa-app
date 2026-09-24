/**
 * The current project's explorer. An Overview row, a filter box, then three
 * foldable categories, Networks, Runs and Reports, always present so the
 * layout is stable. Without a query each category caps at EXPLORER_CAP rows
 * behind a Show all link. A query narrows all three at once, uncapped, with
 * matches highlighted. Renders nothing off a project route or while the
 * sidebar is collapsed.
 */
import { useEffect, useRef, useState, type ReactNode } from "react"
import { ChevronDown, ChevronRight, FileText, LayoutDashboard, Plus } from "lucide-react"
import { matchPath, useLocation, useNavigate } from "react-router"
import { Row } from "@/components/list-rows"
import { PypsaIcon } from "@/components/PypsaIcon"
import { RunStatusDot } from "@/components/run-status"
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group"
import { Kbd } from "@/components/ui/kbd"
import { Spinner } from "@/components/ui/spinner"
import { openRunInPane } from "@/features/runs"
import { createProjectReport, usePendingImports, useProject, useProjectContents } from "@/lib/api/queries"
import { formatRelative } from "@/lib/format"
import { isTypingTarget } from "@/lib/keys"
import { overviewPath, useOpenInProject } from "@/lib/open"
import { canEdit } from "@/lib/roles"
import { runLabel } from "@/lib/run-label"
import {
  isEditorEmpty,
  resolvePage,
  tabKey,
  useTabStore,
  useVisibleTabKeys,
  type TabDescriptor,
} from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { EXPLORER_CAP, matchRanges } from "./explorer-filter"
import { Highlight } from "./Highlight"

/**
 * A category's rows for one query. Every match, uncapped, when there is one,
 * otherwise the first EXPLORER_CAP items with the rest counted for Show all.
 */
function categoryRows<T>(items: T[], label: (item: T) => string, query: string) {
  if (query) {
    const shown = items.filter((item) => matchRanges(label(item), query).length > 0)
    return { shown, moreCount: 0, count: shown.length }
  }
  return {
    shown: items.slice(0, EXPLORER_CAP),
    moreCount: Math.max(0, items.length - EXPLORER_CAP),
    count: items.length,
  }
}

/**
 * A foldable explorer category. The heading toggles the fold, shared across
 * projects via the layout store, and shows its item count only while folded so
 * a shut category never hides that it holds something. `forceFolded` renders
 * folded (a zero-match filter) without touching the stored fold. `action` is
 * an optional control next to the heading (the Reports category's new-report
 * plus) that never toggles the fold.
 */
function Category({
  title,
  count,
  forceFolded,
  action,
  children,
}: {
  title: string
  count: number
  forceFolded?: boolean
  action?: ReactNode
  children: ReactNode
}) {
  const storeFolded = useWorkspaceLayout((s) => s.foldedCategories.includes(title))
  const toggle = useWorkspaceLayout((s) => s.toggleCategory)
  const folded = forceFolded || storeFolded
  const headingId = `explorer-category-${title}`
  return (
    <div className="group flex flex-col" role="group" aria-labelledby={headingId}>
      <div className="flex h-6 shrink-0 items-center gap-1 px-2">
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
          {folded && <span className="ml-1 font-normal tabular-nums opacity-70">{count}</span>}
        </button>
        {action}
      </div>
      {!folded && children}
    </div>
  )
}

/** The Reports heading's new-report control, hidden for a viewer via its caller. */
function NewReportButton({ projectId, open }: { projectId: string; open: (desc: TabDescriptor) => void }) {
  return (
    <button
      type="button"
      aria-label="New report"
      onClick={() => {
        void createProjectReport(projectId).then((report) => {
          if (report) open({ kind: "report", reportId: report.id })
        })
      }}
      className="flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground opacity-0 hover:bg-list-item-hover hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100"
    >
      <Plus className="size-3.5" />
    </button>
  )
}

/** The link below a capped category's visible rows, to the overview's own uncapped section. */
function ShowAllRow({ count, to }: { count: number; to: string }) {
  const navigate = useNavigate()
  return (
    <Row onClick={() => navigate(to)} label={`Show all ${count}`} title={`Show all ${count}`} className="text-muted-foreground" />
  )
}

export function SidebarExplorer({ expanded }: { expanded: boolean }) {
  const { pathname, search } = useLocation()
  const navigate = useNavigate()
  const projectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId
  const { data } = useProjectContents(projectId)
  const { data: project } = useProject(projectId)
  const pending = usePendingImports(projectId)
  const open = useOpenInProject(projectId)
  const visible = useVisibleTabKeys()
  const editorEmpty = useTabStore(isEditorEmpty)
  const runsOpen = useWorkspaceLayout((s) => s.runs)
  const activePaneRun = useWorkspaceLayout((s) => (projectId ? s.paneRuns[projectId]?.active : undefined))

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
  const runs = data?.runs ?? []
  const reports = data?.reports ?? []

  const filteredPending = filtering ? pending.filter((p) => matchRanges(p.label, trimmedQuery).length > 0) : pending
  const networkView = categoryRows(networks, (n) => n.name ?? n.id, trimmedQuery)
  const runView = categoryRows(runs, (r) => runLabel(r.configfile, r.workflow), trimmedQuery)
  const reportView = categoryRows(reports, (r) => r.name, trimmedQuery)
  const networksCount = filteredPending.length + networkView.count

  const resolvedPage = resolvePage(pathname, search)
  const overviewActive =
    resolvedPage?.page.kind === "overview" || (pathname === `/projects/${projectId}` && editorEmpty)

  return (
    <div className="flex flex-col">
      <div className="px-2 py-1">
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
      </div>

      <Row
        active={overviewActive}
        onClick={() => navigate(overviewPath(projectId))}
        icon={<LayoutDashboard className="size-3.5 shrink-0 text-muted-foreground" />}
        label="Overview"
        title="Overview"
      />

      <Category title="Networks" count={networksCount} forceFolded={filtering && networksCount === 0}>
        {filteredPending.map((p) => (
          <Row
            key={p.key}
            disabled
            icon={<Spinner delay={0} className="size-3.5" />}
            label={<Highlight text={p.label} query={trimmedQuery} />}
            subtitle="Importing…"
            title={p.label}
          />
        ))}
        {networkView.shown.map((n) => {
          const desc: TabDescriptor = { kind: "network", networkId: n.id }
          const key = tabKey(desc)
          const label = n.name ?? n.id
          return (
            <Row
              key={key}
              active={visible.has(key)}
              onClick={() => open(desc)}
              icon={<PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />}
              label={<Highlight text={label} query={trimmedQuery} />}
              title={label}
            />
          )
        })}
        {!filtering && networkView.moreCount > 0 && (
          <ShowAllRow count={networkView.count} to={overviewPath(projectId, "networks")} />
        )}
      </Category>

      <Category title="Runs" count={runView.count} forceFolded={filtering && runView.count === 0}>
        {runView.shown.map((run) => {
          const label = runLabel(run.configfile, run.workflow)
          return (
            <Row
              key={run.id}
              active={runsOpen && activePaneRun === run.id}
              onClick={() => openRunInPane(projectId, run.id)}
              icon={<RunStatusDot status={run.status} />}
              label={<Highlight text={label} query={trimmedQuery} />}
              subtitle={formatRelative(run.created_at)}
              title={label}
            />
          )
        })}
        {!filtering && runView.moreCount > 0 && <ShowAllRow count={runView.count} to={overviewPath(projectId, "runs")} />}
      </Category>

      <Category
        title="Reports"
        count={reportView.count}
        forceFolded={filtering && reportView.count === 0}
        action={!!project && canEdit(project.effective_role) && <NewReportButton projectId={projectId} open={open} />}
      >
        {reportView.shown.map((r) => {
          const desc: TabDescriptor = { kind: "report", reportId: r.id }
          const key = tabKey(desc)
          return (
            <Row
              key={key}
              active={visible.has(key)}
              onClick={() => open(desc)}
              icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
              label={<Highlight text={r.name} query={trimmedQuery} />}
              title={r.name}
            />
          )
        })}
        {!filtering && reportView.moreCount > 0 && (
          <ShowAllRow count={reportView.count} to={overviewPath(projectId, "reports")} />
        )}
      </Category>
    </div>
  )
}
