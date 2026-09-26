/**
 * The sidebar header's project switcher: the name/trigger part of the row,
 * the logo living beside it in Sidebar.tsx. On a project route the trigger is
 * two parts, a text button carrying the project name that opens the overview,
 * and a separate chevron button ("Switch project") that opens the menu; off
 * one, a single "Open a project" trigger opens the same menu. Collapsed, both
 * collapse into the initials tile alone. The menu lists the URL project plus
 * recents, up to five (recent-projects.ts). Each item navigates on click,
 * the URL one marked and the personal one badged. On a project route the
 * menu also gets a Project settings item that opens the edit dialog on its
 * own default tab (EditProjectTabs' own General/Members split by role), then
 * an escape hatch to the full list and a way to start a new one.
 */
import { Check, ChevronsUpDown, FolderPlus, Loader2 } from "lucide-react"
import { matchPath, useLocation, useNavigate } from "react-router"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { useNewProject } from "@/features/projects"
import { overviewPath } from "@/lib/open"
import { showDialog } from "@/stores/dialogs"
import { initials, useRecentProjects } from "./recent-projects"

/** The logo/switcher divider, rendered only once the switcher has content beside it. */
function Separator() {
  return (
    <span aria-hidden className="text-muted-foreground">
      /
    </span>
  )
}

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
  const { projects: menuProjects, isPending } = useRecentProjects(urlProjectId)
  const { start, starting } = useNewProject()

  const current = menuProjects.find((p) => p.id === urlProjectId)

  // Gated on the unanswered state, not on a missing `data`, so an errored
  // lookup still renders the trigger and its "All projects" / "New project" menu.
  if (isPending && !current && menuProjects.length === 0) return null

  const label = current?.name ?? "Open a project"

  const menu = (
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
        <DropdownMenuItem onClick={() => showDialog({ kind: "edit-project", projectId: urlProjectId })}>
          Project settings…
        </DropdownMenuItem>
      )}
      <DropdownMenuItem onClick={() => navigate("/projects")}>All projects</DropdownMenuItem>
      <DropdownMenuItem disabled={starting} onClick={start}>
        {starting ? <Loader2 className="size-4 animate-spin" /> : <FolderPlus className="size-4" />}
        New project
      </DropdownMenuItem>
    </DropdownMenuContent>
  )

  // Collapsed: the tile alone is the sole trigger, on or off a project.
  if (!expanded) {
    return (
      <DropdownMenu>
        <DropdownMenuTrigger render={<Button variant="ghost" size="icon" aria-label={label} />}>
          <Tile name={current?.name} />
        </DropdownMenuTrigger>
        {menu}
      </DropdownMenu>
    )
  }

  // Off a project: one trigger, "Open a project", opens the same menu.
  if (!current) {
    return (
      <>
        <Separator />
        <DropdownMenu>
          <DropdownMenuTrigger
            render={
              <Button variant="ghost" size="sm" aria-label="Open a project" className="min-w-0 justify-start gap-1" />
            }
          >
            <span className="truncate">Open a project</span>
            <ChevronsUpDown className="size-4 shrink-0" />
          </DropdownMenuTrigger>
          {menu}
        </DropdownMenu>
      </>
    )
  }

  // On a project: the name navigates to the overview, a separate chevron
  // trigger opens the switcher menu.
  return (
    <>
      <Separator />
      <Button
        variant="ghost"
        size="sm"
        className="min-w-0 justify-start"
        onClick={() => navigate(overviewPath(current.id))}
      >
        <span className="truncate">{current.name}</span>
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger render={<Button variant="ghost" size="icon-sm" aria-label="Switch project" />}>
          <ChevronsUpDown className="size-4" />
        </DropdownMenuTrigger>
        {menu}
      </DropdownMenu>
    </>
  )
}
