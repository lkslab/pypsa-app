import { useState } from "react"
import { Navigate, useNavigate } from "react-router"
import { useProjects } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { NewChatComposer } from "./NewChatComposer"

/** Once a send begins the composer stays mounted, since the send's own project creation refetches the list and would otherwise unmount it. */
export default function Landing() {
  const { agent } = useAuth()
  const navigate = useNavigate()
  const { data, isLoading, isError } = useProjects()
  const [engaged, setEngaged] = useState(false)

  const showComposer =
    engaged || (!isLoading && !isError && agent === "ready" && (data?.meta.total ?? 0) === 0)

  if (showComposer) {
    return (
      <NewChatComposer
        onSendingChange={(sending) => {
          if (sending) setEngaged(true)
        }}
        onStarted={(projectId) => navigate(`/projects/${projectId}`)}
      />
    )
  }
  if (isLoading) return null
  return <Navigate to="/projects" replace />
}
