/**
 * The current project's explorer: three foldable categories, Networks, Runs
 * and Reports, always present so the layout is stable. Replaces the old
 * project tree body - Files and the workdir tree are gone. Renders nothing
 * off a project route or while the sidebar is collapsed.
 */
import { ChevronDown, ChevronRight, FileText } from "lucide-react"
import { matchPath, useLocation } from "react-router"
import { Row } from "@/components/list-rows"
import { PypsaIcon } from "@/components/PypsaIcon"
import { RunStatusDot } from "@/components/run-status"
import { useProjectContents } from "@/lib/api/queries"
import { useOpenInProject } from "@/lib/open"
import { runLabel } from "@/lib/run-label"
import { tabKey, useVisibleTabKeys, type TabDescriptor } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

/**
 * A foldable explorer category. The heading toggles the fold, shared across
 * projects via the layout store, and shows its item count only while folded so
 * a shut category never hides that it holds something.
 */
function Category({
  title,
  count,
  children,
}: {
  title: string
  count: number
  children: React.ReactNode
}) {
  const folded = useWorkspaceLayout((s) => s.foldedCategories.includes(title))
  const toggle = useWorkspaceLayout((s) => s.toggleCategory)
  return (
    <div className="group flex flex-col">
      <div className="flex h-6 shrink-0 items-center gap-1 px-2">
        <button
          type="button"
          aria-expanded={!folded}
          onClick={() => toggle(title)}
          className="flex flex-1 items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          {folded ? <ChevronRight className="size-3" /> : <ChevronDown className="size-3" />}
          <span>{title}</span>
          {folded && <span className="ml-1 font-normal tabular-nums opacity-70">{count}</span>}
        </button>
      </div>
      {!folded && children}
    </div>
  )
}

export function SidebarExplorer({ expanded }: { expanded: boolean }) {
  const { pathname } = useLocation()
  const projectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId
  const { data } = useProjectContents(projectId)
  const open = useOpenInProject(projectId)
  const visible = useVisibleTabKeys()

  if (!expanded || !projectId) return null

  const networks = (data?.networks ?? []).map((n) => ({
    desc: { kind: "network", networkId: n.id } as TabDescriptor,
    label: n.name ?? n.id,
  }))
  const reports = (data?.reports ?? []).map((r) => ({
    desc: { kind: "report", reportId: r.id } as TabDescriptor,
    label: r.name,
  }))
  const runs = data?.runs ?? []

  return (
    <div className="flex flex-col">
      <Category title="Networks" count={networks.length}>
        {networks.map((row) => {
          const key = tabKey(row.desc)
          return (
            <Row
              key={key}
              active={visible.has(key)}
              onClick={() => open(row.desc)}
              icon={<PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />}
              label={row.label}
              title={row.label}
            />
          )
        })}
      </Category>
      <Category title="Runs" count={runs.length}>
        {runs.map((run) => {
          const desc = { kind: "run", runId: run.id } as TabDescriptor
          const key = tabKey(desc)
          const label = runLabel(run.configfile, run.workflow)
          return (
            <Row
              key={key}
              active={visible.has(key)}
              onClick={() => open(desc)}
              icon={<RunStatusDot status={run.status} />}
              label={label}
              title={label}
            />
          )
        })}
      </Category>
      <Category title="Reports" count={reports.length}>
        {reports.map((row) => {
          const key = tabKey(row.desc)
          return (
            <Row
              key={key}
              active={visible.has(key)}
              onClick={() => open(row.desc)}
              icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
              label={row.label}
              title={row.label}
            />
          )
        })}
      </Category>
    </div>
  )
}
