/**
 * Creates a project and navigates there, leaving no session behind so the
 * chat opens on the new-chat composer. The backend assigns the
 * "Untitled project N" placeholder and the project names itself from the
 * first exchange with the assistant, so no settings dialog opens here.
 */
import { useState } from "react"
import { useNavigate } from "react-router"
import { useCreateProject } from "@/lib/api/queries"

export function useNewProject(): { start: () => void; starting: boolean } {
  const navigate = useNavigate()
  const createProject = useCreateProject()
  const [starting, setStarting] = useState(false)

  const start = () => {
    void (async () => {
      setStarting(true)
      let project
      try {
        project = await createProject.mutateAsync({})
      } catch {
        // The mutation has already reported it.
        setStarting(false)
        return
      }
      navigate(`/projects/${project.id}`)
    })()
  }

  return { start, starting }
}
