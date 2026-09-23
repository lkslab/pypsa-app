/**
 * The sidebar's project switcher, a dropdown on the header's project row. On a
 * project route the trigger shows that project's tile and name; off one it
 * reads "Open a project". The menu lists the URL project plus recents, up to
 * five, each navigating on click and the URL one marked and the personal one
 * badged, then on a project route a Project settings item opening the edit
 * dialog on General for it, then an escape hatch to the full list and a way
 * to start a new one. Collapsed, the trigger shrinks to the tile alone and
 * opens the same menu.
 */
import { Check, ChevronsUpDown, FolderPlus, Loader2 } from "lucide-react"
import { matchPath, useLocation, useNavigate } from "react-router"
import { Badge } from "@/components/ui/badge"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { SidebarMenuButton, SidebarMenuItem } from "@/components/ui/sidebar"
import { useNewProject } from "@/features/projects"
import { PROJECT_NAME_LOOKUP, useProjects } from "@/lib/api/queries"
import { showDialog } from "@/stores/dialogs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

/** First two letters of the name, for the switcher's tile. */
const initials = (name: string) => name.slice(0, 2).toUpperCase()

/** The trigger's tile: initials on a project, an empty dashed square off one. */
function Tile({ name }: { name?: string }) {
  if (!name) {
    return (
      <div
        aria-hidden
        className="flex size-8 shrink-0 items-center justify-center rounded-lg border border-dashed border-muted-foreground/40"
      />
    )
  }
  return (
    <div
      aria-hidden
      className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-sidebar-accent text-xs font-medium text-sidebar-accent-foreground"
    >
      {initials(name)}
    </div>
  )
}

export function ProjectSwitcher({ expanded }: { expanded: boolean }) {
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const urlProjectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId ?? ""
  const currentProjectId = useWorkspaceLayout((s) => s.currentProjectId)
  const recentProjects = useWorkspaceLayout((s) => s.recentProjects)
  const { data, isPending } = useProjects(PROJECT_NAME_LOOKUP)
  const { start, starting } = useNewProject()

  const rows = new Map((data?.data ?? []).map((p) => [p.id, { name: p.name, isPersonal: p.is_personal }] as const))
  // Ids the query no longer returns are deleted projects, so they are dropped.
  const resolve = (ids: string[]) =>
    ids.flatMap((id) => (rows.has(id) ? [{ id, ...rows.get(id)! }] : []))

  const [current] = resolve(urlProjectId ? [urlProjectId] : [])

  const resolvedRecents = resolve([...new Set([currentProjectId, ...recentProjects])])
  // The URL project drives the trigger and must show in the menu, marked, even
  // if it hasn't made it into recents yet.
  const menuProjects = (
    urlProjectId && !resolvedRecents.some((p) => p.id === urlProjectId)
      ? [...resolve([urlProjectId]), ...resolvedRecents]
      : resolvedRecents
  ).slice(0, 5)

  // Gated on the unanswered state, not on a missing `data`, so an errored
  // lookup still renders the trigger and its "All projects" / "New project" menu.
  if (isPending && !current && menuProjects.length === 0) return null

  const label = current?.name ?? "Open a project"

  return (
    <SidebarMenuItem>
      <DropdownMenu>
        <DropdownMenuTrigger
          render={
            <SidebarMenuButton
              size="lg"
              aria-label={label}
              className="data-open:bg-sidebar-accent data-open:text-sidebar-accent-foreground"
            />
          }
        >
          <Tile name={current?.name} />
          {expanded && (
            <>
              <span className="truncate text-left text-sm font-medium">{label}</span>
              <ChevronsUpDown className="ml-auto size-4 shrink-0" />
            </>
          )}
        </DropdownMenuTrigger>
        <DropdownMenuContent side="right" align="start" className="min-w-56">
          {menuProjects.map((p) => (
            <DropdownMenuItem
              key={p.id}
              aria-current={p.id === urlProjectId ? "true" : undefined}
              onClick={() => navigate(`/projects/${p.id}`)}
            >
              {p.id === urlProjectId ? <Check className="size-4" /> : <span className="size-4" />}
              <span className="truncate">{p.name}</span>
              {p.isPersonal && (
                <Badge variant="secondary" className="ml-auto">
                  Personal
                </Badge>
              )}
            </DropdownMenuItem>
          ))}
          {menuProjects.length > 0 && <DropdownMenuSeparator />}
          {urlProjectId && (
            <DropdownMenuItem
              onClick={() => showDialog({ kind: "edit-project", projectId: urlProjectId, tab: "general" })}
            >
              Project settings…
            </DropdownMenuItem>
          )}
          <DropdownMenuItem onClick={() => navigate("/projects")}>All projects</DropdownMenuItem>
          <DropdownMenuItem disabled={starting} onClick={start}>
            {starting ? <Loader2 className="size-4 animate-spin" /> : <FolderPlus className="size-4" />}
            New project
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </SidebarMenuItem>
  )
}
