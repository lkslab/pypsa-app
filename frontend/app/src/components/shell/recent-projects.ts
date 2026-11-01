/**
 * A user's recently opened projects. The active project goes first if missing
 * from the store's own recents, ids the project list no longer returns are
 * dropped (a deleted project), and the result is capped at five.
 */
import { PROJECT_NAME_LOOKUP, useProjects } from "@/lib/api/queries"
import type { ProjectRole } from "@/lib/roles"
import { useProjectId } from "@/workspace"
import { RECENTS_CAP, useSidebarState } from "./sidebar-state"

export interface RecentProject {
  id: string
  name: string
  role: ProjectRole
}

/** First two letters of a project's name, for the switcher's initials tile. */
export const initials = (name: string) => name.slice(0, 2).toUpperCase()

export function useRecentProjects(): {
  projects: RecentProject[]
  isPending: boolean
} {
  const activeProjectId = useProjectId()
  const recentProjects = useSidebarState((s) => s.recentProjects)
  const { data, isPending } = useProjects(PROJECT_NAME_LOOKUP)

  const rows = new Map(
    (data?.data ?? []).map((p) => [p.id, { name: p.name, role: p.effective_role }] as const),
  )
  // Ids the query no longer returns are deleted projects, so they are dropped.
  const resolve = (ids: string[]): RecentProject[] =>
    ids.flatMap((id) => (rows.has(id) ? [{ id, ...rows.get(id)! }] : []))

  const resolvedRecents = resolve(recentProjects)
  // The active project must show, marked, even if it hasn't made it into recents yet.
  const projects = (
    activeProjectId && !resolvedRecents.some((p) => p.id === activeProjectId)
      ? [...resolve([activeProjectId]), ...resolvedRecents]
      : resolvedRecents
  ).slice(0, RECENTS_CAP)

  return { projects, isPending }
}
