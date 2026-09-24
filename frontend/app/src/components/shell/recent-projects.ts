/**
 * A user's recently opened projects. The URL project goes first if missing
 * from the store's own recents, ids the project list no longer returns are
 * dropped (a deleted project), and the result is capped at five. Shared by
 * the switcher's menu and the off-project sidebar body (RecentProjects.tsx)
 * so both read the same resolved list.
 */
import { PROJECT_NAME_LOOKUP, useProjects } from "@/lib/api/queries"
import type { ProjectRole } from "@/lib/roles"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

export interface RecentProject {
  id: string
  name: string
  role: ProjectRole
  isPersonal: boolean
}

const RECENTS_CAP = 5

/** First two letters of a project's name, for its initials tile — the switcher
 *  trigger's and RecentProjects' rows alike. */
export const initials = (name: string) => name.slice(0, 2).toUpperCase()

export function useRecentProjects(urlProjectId?: string): {
  projects: RecentProject[]
  isPending: boolean
} {
  const currentProjectId = useWorkspaceLayout((s) => s.currentProjectId)
  const recentProjects = useWorkspaceLayout((s) => s.recentProjects)
  const { data, isPending } = useProjects(PROJECT_NAME_LOOKUP)

  const rows = new Map(
    (data?.data ?? []).map(
      (p) => [p.id, { name: p.name, role: p.effective_role, isPersonal: p.is_personal }] as const,
    ),
  )
  // Ids the query no longer returns are deleted projects, so they are dropped.
  const resolve = (ids: string[]): RecentProject[] =>
    ids.flatMap((id) => (rows.has(id) ? [{ id, ...rows.get(id)! }] : []))

  const resolvedRecents = resolve([...new Set([currentProjectId, ...recentProjects])])
  // The URL project must show, marked, even if it hasn't made it into recents yet.
  const projects = (
    urlProjectId && !resolvedRecents.some((p) => p.id === urlProjectId)
      ? [...resolve([urlProjectId]), ...resolvedRecents]
      : resolvedRecents
  ).slice(0, RECENTS_CAP)

  return { projects, isPending }
}
