import { useMemo } from "react"
import type { ProjectResponse, Visibility } from "@/lib/api/client"
import { useProjects } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"

/** The facet value standing for rows filed under no project at all. */
export const NO_PROJECT = "none"

/** Projects by id, for naming one. Includes the ones the caller can only read. */
export function useProjectLookup(): Map<string, ProjectResponse> {
  const projects = useProjects().data?.data
  return useMemo(() => new Map((projects ?? []).map((p) => [p.id, p])), [projects])
}

/**
 * The projects something can actually be filed under. The list answers with
 * other people's public projects too, and attaching to one is refused, so the
 * menu offers only what the caller owns. Single-user mode owns everything.
 */
export function useOwnProjects(): ProjectResponse[] {
  const projects = useProjects().data?.data
  const { user } = useAuth()
  return useMemo(
    () => (projects ?? []).filter((p) => !user || p.user_id === user.id),
    [projects, user],
  )
}

/** Facet options: every project the caller has, plus the unassigned rows. */
export function useProjectFacetOptions() {
  const projects = useProjects().data?.data
  return useMemo(
    () => [
      ...(projects ?? []).map((p) => ({ value: p.id, label: p.name })),
      { value: NO_PROJECT, label: "No project" },
    ],
    [projects],
  )
}

/**
 * What an object's reach reads as. The visibility is the effective one the
 * server reports. The project is named because it is what decides it.
 */
export const reachLabel = (visibility: Visibility, projectName?: string) =>
  `${visibility === "public" ? "Public" : "Private"}${projectName ? ` via ${projectName}` : ""}`
