import { useProjectLookup } from "./data"

/** The project column's cell. An id says nothing to a reader, so it names the project. */
export function ProjectCell({ projectId }: { projectId: string }) {
  const lookup = useProjectLookup()
  return <>{lookup.get(projectId)?.name ?? "–"}</>
}
