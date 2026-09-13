import { useMemo } from "react"
import type { ProjectResponse } from "@/lib/api/client"
import { useProjects } from "@/lib/api/queries"

/** Projects by id, for naming one. Includes the ones the caller can only read. */
export function useProjectLookup(): Map<string, ProjectResponse> {
  const projects = useProjects().data?.data
  return useMemo(() => new Map((projects ?? []).map((p) => [p.id, p])), [projects])
}

/** Facet options: every project the caller has, since every network, run and report belongs to one there is no unassigned option. */
export function useProjectFacetOptions() {
  const projects = useProjects().data?.data
  return useMemo(() => (projects ?? []).map((p) => ({ value: p.id, label: p.name })), [projects])
}
