/**
 * The sidebar's projects body. The project in the URL, and only there, shows its
 * tree of files, networks, reports and runs inline. Recently visited projects
 * sit below under a Recent label as plain rows that navigate on click, and off a
 * project route that is all there is. The tree's categories fold shut globally
 * via the layout store, and an escape hatch links to all projects. Collapsed,
 * the whole thing shrinks to one avatar tile per project, the URL project
 * first. Recency is driven by navigation, so there is nothing to open or close.
 */
import { useMemo } from "react"
import { ChevronDown, ChevronRight, FileText, Folder, FolderOpen } from "lucide-react"
import { Link, matchPath, useLocation, useNavigate } from "react-router"
import { Empty as PanelEmpty, Row } from "@/components/list-rows"
import { PypsaIcon } from "@/components/PypsaIcon"
import { SidebarGroup, SidebarGroupLabel } from "@/components/ui/sidebar"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { RunStatusDot } from "@/components/run-status"
import { PROJECT_NAME_LOOKUP, useProjectContents, useProjects, useWorkdirDir } from "@/lib/api/queries"
import { WorkdirTree } from "@/features/projects"
import { useOpenInProject } from "@/lib/open"
import { canEdit } from "@/lib/roles"
import { groupsOf, tabKey, useTabStore, type TabDescriptor } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { cn } from "@/lib/utils"

/** First two letters of the name, for a collapsed tile. */
const initials = (name: string) => name.slice(0, 2).toUpperCase()

/** Repo name from a workflow URL, the run's fallback label. */
const repoName = (workflow: string) => workflow.replace(/\.git$/, "").split("/").filter(Boolean).pop() ?? workflow

/** Basename of the config file, the run's label when it has one. */
const runLabel = (configfile: string | null | undefined, workflow: string) =>
  configfile?.split("/").pop() || repoName(workflow)

/**
 * A foldable tree category. The heading toggles the fold, shared across projects
 * via the layout store, and shows its item count only while folded so a shut
 * category never hides that it holds something.
 */
function Category({ title, count, children }: { title: string; count: number; children: React.ReactNode }) {
  const folded = useWorkspaceLayout((s) => s.foldedCategories.includes(title))
  const toggle = useWorkspaceLayout((s) => s.toggleCategory)
  return (
    <div className="flex flex-col">
      <button
        type="button"
        aria-expanded={!folded}
        onClick={() => toggle(title)}
        className="flex h-6 shrink-0 items-center gap-1 px-2 text-xs font-medium text-muted-foreground hover:text-foreground"
      >
        {folded ? <ChevronRight className="size-3" /> : <ChevronDown className="size-3" />}
        <span>{title}</span>
        {folded && <span className="ml-1 font-normal tabular-nums opacity-70">{count}</span>}
      </button>
      {!folded && children}
    </div>
  )
}

/**
 * The tabs on screen right now, one per editor group. Split view shows two at
 * once, and the tree marks both rather than picking a winner.
 */
function useVisibleKeys(): Set<string> {
  const groups = useTabStore(groupsOf)
  return useMemo(() => new Set(groups.flatMap((g) => (g.activeKey ? [g.activeKey] : []))), [groups])
}

/**
 * The current project's contents, indented under its row. Networks and reports
 * open as tabs, runs go to their own pages. Empty categories vanish, and loading
 * or error states render nothing rather than prose in the rail.
 */
function ProjectTree({ projectId, canPromote }: { projectId: string; canPromote: boolean }) {
  const { data } = useProjectContents(projectId)
  const { data: workdir } = useWorkdirDir(projectId, "")
  const open = useOpenInProject(projectId)
  const visible = useVisibleKeys()
  const navigate = useNavigate()

  if (!data?.networks) return null

  const networks = data.networks.map((n) => ({
    desc: { kind: "network", networkId: n.id } as TabDescriptor,
    label: n.name ?? n.id,
    icon: <PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />,
  }))
  const reports = data.reports.map((r) => ({
    desc: { kind: "report", reportId: r.id } as TabDescriptor,
    label: r.name,
    icon: <FileText className="size-3.5 shrink-0 text-muted-foreground" />,
  }))

  // Contents loaded but empty. A blank tree reads as a failed load, so say so.
  const isEmpty = networks.length === 0 && reports.length === 0 && data.runs.length === 0

  return (
    <div className="pl-2">
      {isEmpty && <PanelEmpty>No items yet</PanelEmpty>}
      {networks.length > 0 && (
        <Category title="Networks" count={networks.length}>
          {networks.map((row) => {
            const key = tabKey(row.desc)
            return (
              <Row
                key={key}
                active={visible.has(key)}
                onClick={() => open(row.desc)}
                icon={row.icon}
                label={row.label}
                title={row.label}
              />
            )
          })}
        </Category>
      )}
      {reports.length > 0 && (
        <Category title="Reports" count={reports.length}>
          {reports.map((row) => {
            const key = tabKey(row.desc)
            return (
              <Row
                key={key}
                active={visible.has(key)}
                onClick={() => open(row.desc)}
                icon={row.icon}
                label={row.label}
                title={row.label}
              />
            )
          })}
        </Category>
      )}
      {data.runs.length > 0 && (
        <Category title="Runs" count={data.runs.length}>
          {data.runs.map((run) => {
            const label = runLabel(run.configfile, run.workflow)
            return (
              <Row
                key={run.id}
                onClick={() => navigate(`/runs/${run.id}`)}
                icon={<RunStatusDot status={run.status} />}
                label={label}
                title={label}
              />
            )
          })}
        </Category>
      )}
      {workdir?.entries?.length ? (
        <Category title="Files" count={workdir.entries.length}>
          <WorkdirTree
            projectId={projectId}
            openDiff={() => open({ kind: "changes" })}
            canPromote={canPromote}
          />
        </Category>
      ) : null}
    </div>
  )
}

export function SidebarProjects({ expanded }: { expanded: boolean }) {
  const currentProjectId = useWorkspaceLayout((s) => s.currentProjectId)
  const recentProjects = useWorkspaceLayout((s) => s.recentProjects)
  const { pathname } = useLocation()
  const urlProjectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId ?? ""
  const { data } = useProjects(PROJECT_NAME_LOOKUP)

  const names = new Map((data?.data ?? []).map((p) => [p.id, p.name] as const))
  // Only the current project renders a tree, so only its role is looked up.
  const roles = new Map((data?.data ?? []).map((p) => [p.id, p.effective_role] as const))
  // Ids the query no longer returns are deleted projects, so they are dropped.
  const resolve = (ids: string[]) => ids.flatMap((id) => (names.has(id) ? [{ id, name: names.get(id)! }] : []))
  // The shown project is the one in the URL; off a project route there is none.
  const [current] = resolve(urlProjectId ? [urlProjectId] : [])
  // The persisted current project is just the freshest recents entry.
  const recent = resolve([...new Set([currentProjectId, ...recentProjects])].filter((id) => id && id !== urlProjectId))

  if (!current && recent.length === 0) return null

  if (!expanded) {
    // The URL project first, then recents, one avatar tile each.
    const tiles = current ? [current, ...recent] : recent
    return (
      <div className="flex flex-col items-center gap-1 py-1">
        {tiles.map((p) => (
          <Tooltip key={p.id}>
            <TooltipTrigger render={<span />}>
              <Link
                to={`/projects/${p.id}`}
                aria-label={p.name}
                aria-current={p.id === urlProjectId ? "page" : undefined}
                className={cn(
                  "flex size-8 items-center justify-center rounded-full text-2xs font-medium",
                  p.id === urlProjectId
                    ? "bg-accent text-accent-foreground"
                    : "bg-muted text-muted-foreground hover:bg-list-item-hover hover:text-foreground",
                )}
              >
                {initials(p.name)}
              </Link>
            </TooltipTrigger>
            <TooltipContent side="right">{p.name}</TooltipContent>
          </Tooltip>
        ))}
      </div>
    )
  }

  return (
    <SidebarGroup className="gap-0.5 p-0">
      <SidebarGroupLabel>Projects</SidebarGroupLabel>
      {current && (
        <div>
          <div className="flex h-8 items-center gap-2 rounded-sm bg-accent pl-2 pr-2 text-sm text-accent-foreground">
            <Link
              to={`/projects/${current.id}`}
              aria-current="page"
              className="flex min-w-0 flex-1 items-center gap-2"
            >
              <FolderOpen className="size-4 shrink-0" />
              <span className="truncate">{current.name}</span>
            </Link>
          </div>
          <ProjectTree projectId={current.id} canPromote={canEdit(roles.get(current.id) ?? "viewer")} />
        </div>
      )}
      {recent.length > 0 && <SidebarGroupLabel>Recent</SidebarGroupLabel>}
      {recent.map((p) => (
        <Link
          key={p.id}
          to={`/projects/${p.id}`}
          className="flex h-8 items-center gap-2 rounded-sm pl-2 pr-2 text-sm text-muted-foreground hover:bg-list-item-hover hover:text-foreground"
        >
          <Folder className="size-4 shrink-0" />
          <span className="truncate">{p.name}</span>
        </Link>
      ))}
      <Link
        to="/projects"
        className="flex h-8 items-center gap-2 rounded-sm pl-2 pr-2 text-sm text-muted-foreground hover:bg-list-item-hover hover:text-foreground"
      >
        <span className="truncate pl-6">All projects</span>
      </Link>
    </SidebarGroup>
  )
}
