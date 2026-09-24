/**
 * The current project's explorer: three foldable categories, Networks, Runs
 * and Reports, always present so the layout is stable. Replaces the old
 * project tree body - Files and the workdir tree are gone. Renders nothing
 * off a project route or while the sidebar is collapsed.
 */
import { ChevronDown, ChevronRight, FileText, MoreHorizontal, Pencil, Plus } from "lucide-react"
import { matchPath, useLocation } from "react-router"
import { IconButton } from "@/components/icon-button"
import { Row } from "@/components/list-rows"
import { PypsaIcon } from "@/components/PypsaIcon"
import { RunStatusDot } from "@/components/run-status"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { createProjectReport, useProject, useProjectContents } from "@/lib/api/queries"
import { useOpenInProject } from "@/lib/open"
import { canEdit } from "@/lib/roles"
import { runLabel } from "@/lib/run-label"
import { showDialog } from "@/stores/dialogs"
import { tabKey, useVisibleTabKeys, type TabDescriptor } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

/**
 * A foldable explorer category. The heading toggles the fold, shared across
 * projects via the layout store, and shows its item count only while folded so
 * a shut category never hides that it holds something. `action` is an optional
 * control next to the heading (the Networks category's import plus, the
 * Reports category's new-report plus) that never toggles the fold.
 */
function Category({
  title,
  count,
  action,
  children,
}: {
  title: string
  count: number
  action?: React.ReactNode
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
        {action}
      </div>
      {!folded && children}
    </div>
  )
}

/**
 * A category heading's plus, shown while the heading is hovered or the control
 * focused, so an empty category still says where its first item comes from.
 * Hidden for a viewer via its caller.
 */
function HeadingPlus({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      aria-label={label}
      onClick={onClick}
      className="flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground opacity-0 hover:bg-list-item-hover hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100"
    >
      <Plus className="size-3.5" />
    </button>
  )
}

/** The Networks heading's control: the import dialog, filed under this project. */
function ImportNetworkButton({ projectId }: { projectId: string }) {
  return <HeadingPlus label="Import network" onClick={() => showDialog({ kind: "uploadNetwork", projectId })} />
}

/** The Reports heading's control: a fresh report, opened as a tab once it exists. */
function NewReportButton({ projectId, open }: { projectId: string; open: (desc: TabDescriptor) => void }) {
  return (
    <HeadingPlus
      label="New report"
      onClick={() => {
        void createProjectReport(projectId).then((report) => {
          if (report) open({ kind: "report", reportId: report.id })
        })
      }}
    />
  )
}

export function SidebarExplorer({ expanded }: { expanded: boolean }) {
  const { pathname } = useLocation()
  const projectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId
  const { data } = useProjectContents(projectId)
  const { data: project } = useProject(projectId)
  const open = useOpenInProject(projectId)
  const visible = useVisibleTabKeys()

  if (!expanded || !projectId) return null

  const editable = !!project && canEdit(project.effective_role)
  const networks = (data?.networks ?? []).map((n) => ({
    desc: { kind: "network", networkId: n.id } as TabDescriptor,
    id: n.id,
    name: n.name ?? null,
    label: n.name ?? n.id,
  }))
  const reports = (data?.reports ?? []).map((r) => ({
    desc: { kind: "report", reportId: r.id } as TabDescriptor,
    label: r.name,
  }))
  const runs = data?.runs ?? []

  return (
    <div className="flex flex-col">
      <Category
        title="Networks"
        count={networks.length}
        action={editable && <ImportNetworkButton projectId={projectId} />}
      >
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
              trailing={
                editable && (
                  // The menu sits inside the row's click target, so its
                  // clicks must not also open the network's tab.
                  <div onClick={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
                    <DropdownMenu>
                      <DropdownMenuTrigger
                        render={
                          <IconButton
                            label={`Actions for ${row.label}`}
                            size="icon-xs"
                            className="opacity-0 group-hover/item:opacity-100 focus-visible:opacity-100 data-popup-open:opacity-100"
                          />
                        }
                      >
                        <MoreHorizontal className="size-3.5" />
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem
                          onClick={() => showDialog({ kind: "renameNetwork", id: row.id, name: row.name })}
                        >
                          <Pencil className="size-4" />
                          Rename
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </div>
                )
              }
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
      <Category
        title="Reports"
        count={reports.length}
        action={editable && <NewReportButton projectId={projectId} open={open} />}
      >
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
