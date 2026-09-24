/**
 * Names a project and navigates there, leaving no session behind so the
 * workspace opens on the launch page. The workspace stays empty, the
 * assistant clones a workflow into it on request. Opens the edit-project
 * dialog on General right after, since the `Untitled project N` name is a
 * placeholder the caller almost always wants to replace immediately.
 */
import { useState } from "react"
import { useNavigate } from "react-router"
import type { ProjectResponse } from "@/lib/api/client"
import { PROJECT_NAME_LOOKUP, useCreateProject, useProjects } from "@/lib/api/queries"
import { showDialog } from "@/stores/dialogs"

/** Lowest N such that `Untitled project N` is not already in the list, starting at 1. */
function untitledName(projects: ProjectResponse[]): string {
  const taken = new Set(
    projects
      .map((p) => /^Untitled project (\d+)$/.exec(p.name)?.[1])
      .filter((n): n is string => n !== undefined)
      .map(Number),
  )
  let n = 1
  while (taken.has(n)) n++
  return `Untitled project ${n}`
}

export function useNewProject(): { start: () => void; starting: boolean } {
  const navigate = useNavigate()
  const createProject = useCreateProject()
  const { data } = useProjects(PROJECT_NAME_LOOKUP)
  const [starting, setStarting] = useState(false)

  const start = () => {
    void (async () => {
      setStarting(true)
      let project
      try {
        project = await createProject.mutateAsync({ name: untitledName(data?.data ?? []) })
      } catch {
        // The mutation has already reported it.
        setStarting(false)
        return
      }
      navigate(`/projects/${project.id}`)
      showDialog({ kind: "edit-project", projectId: project.id, tab: "general" })
    })()
  }

  return { start, starting }
}
