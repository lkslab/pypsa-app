/**
 * The sidebar's off-project body. Lists the caller's recent projects
 * (recent-projects.ts, shared with the switcher), one row each with a tile,
 * the name and a role subtitle, then a link to the full list. With no
 * recents only that link shows.
 */
import { useNavigate } from "react-router"
import { Row } from "@/components/list-rows"
import { ROLE_LABEL } from "@/lib/roles"
import { useAuth } from "@/stores/auth"
import { useRecentProjects, type RecentProject } from "./recent-projects"

/** Initials tile, the switcher trigger's tile at row size. */
function Tile({ name }: { name: string }) {
  return (
    <div
      aria-hidden
      className="flex size-6 shrink-0 items-center justify-center rounded-md bg-sidebar-accent text-2xs font-medium text-sidebar-accent-foreground"
    >
      {name.slice(0, 2).toUpperCase()}
    </div>
  )
}

/** Role plus a personal marker, the role dropped in local mode, like the overview's own Role row. */
function subtitle(project: RecentProject, isLocal: boolean): string | undefined {
  const parts = [...(isLocal ? [] : [ROLE_LABEL[project.role]]), ...(project.isPersonal ? ["personal"] : [])]
  return parts.length > 0 ? parts.join(", ") : undefined
}

export function RecentProjects({ expanded }: { expanded: boolean }) {
  const navigate = useNavigate()
  const { deploymentMode } = useAuth()
  const { projects } = useRecentProjects()

  if (!expanded) return null

  return (
    <div className="flex flex-col">
      {projects.length > 0 && (
        <div className="flex h-6 shrink-0 items-center px-2">
          <span className="text-xs font-medium text-muted-foreground">Recent projects</span>
        </div>
      )}
      {projects.map((p) => (
        <Row
          key={p.id}
          onClick={() => navigate(`/projects/${p.id}`)}
          icon={<Tile name={p.name} />}
          label={p.name}
          subtitle={subtitle(p, deploymentMode === "local")}
          title={p.name}
        />
      ))}
      <Row onClick={() => navigate("/projects")} label="All projects" title="All projects" />
    </div>
  )
}
