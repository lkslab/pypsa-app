/**
 * Opens the runs pane the moment a run dispatched from the chat session on
 * screen goes live, so a viewer who just asked the assistant to launch
 * something sees it start without hunting for it. Every run seen at mount is
 * remembered but never opened, so the pane never pops open on its own just
 * because the viewer navigated to a project with runs already going. Runs
 * belonging to another chat session, or with no session at all, never open it.
 */
import { useEffect, useRef } from "react"
import { isTerminalRun, useProjectRuns } from "@/lib/api/queries"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

export function useAutoOpenRunsPane(projectId: string): void {
  const { data } = useProjectRuns(projectId)
  const seenRef = useRef<{ projectId: string; ids: Set<string> } | null>(null)

  useEffect(() => {
    if (!data) return
    if (!seenRef.current || seenRef.current.projectId !== projectId) {
      seenRef.current = { projectId, ids: new Set(data.data.map((r) => r.id)) }
      return
    }
    const seen = seenRef.current.ids
    const { activeSessions, subagentSessions, openRunInPane } = useWorkspaceLayout.getState()
    const chatSessionId = activeSessions[projectId]
    const subagentId = subagentSessions[projectId]
    for (const run of data.data) {
      if (seen.has(run.id)) continue
      seen.add(run.id)
      if (isTerminalRun(run.status)) continue
      if (run.agent_session_id && (run.agent_session_id === chatSessionId || run.agent_session_id === subagentId)) {
        openRunInPane(projectId, run.id)
      }
    }
  }, [data, projectId])
}
