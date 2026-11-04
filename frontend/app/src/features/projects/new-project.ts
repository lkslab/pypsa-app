import { useNavigate } from "react-router"
import { useCreateProject } from "@/lib/api/queries"

/**
 * Creates a project with the backend's placeholder name and navigates to it.
 * `starting` is true while the POST is in flight. A failed create stays put.
 */
export function useNewProject(): { start: () => void; starting: boolean } {
  const navigate = useNavigate()
  const createProject = useCreateProject()

  const start = () => {
    // mutateAsync, because mutate's per-call onSuccess is dropped when the trigger unmounts.
    createProject.mutateAsync({}).then(
      (project) => navigate(`/projects/${project.id}`),
      () => {},
    )
  }

  return { start, starting: createProject.isPending }
}
