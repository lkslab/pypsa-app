/**
 * The assistant as a side panel of a project workspace. Same chat as the global
 * page, but every session it opens or starts belongs to this project, which is
 * also what the agent is allowed to reach. The open session lives in the layout
 * store, so each project comes back to the one it was left on. The panel swaps
 * between the conversation and a full session-history view.
 */
import { useState } from "react"
import { History, Sparkles } from "lucide-react"
import { Button } from "@/components/ui/button"
import { ChatPane } from "@/features/assistant/ChatPane"
import { SessionHistory } from "@/features/assistant/SessionHistory"
import { RunStatusDot } from "@/features/runs/status"
import type { RunStatus } from "@/lib/api/client"
import { projectFilterQ, useAgentSessions, useCreateAgentSession } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

export default function ProjectAssistantPanel({ projectId }: { projectId: string }) {
  const { agentEnabled, mode } = useAuth()
  const openedId = useWorkspaceLayout((s) => s.activeSessions[projectId])
  const setActiveSession = useWorkspaceLayout((s) => s.setActiveSession)
  const [showHistory, setShowHistory] = useState(false)
  const { data: sessions } = useAgentSessions(
    projectFilterQ(projectId),
    agentEnabled && mode !== "loading",
  )
  const createSession = useCreateAgentSession({
    projectId,
    onCreated: (session) => {
      setActiveSession(projectId, session.id)
      setShowHistory(false)
    },
  })

  if (mode === "loading" || !agentEnabled) return null

  // Nothing remembered, or a remembered session that has since been deleted,
  // lands on the most recently touched one, which is where the reader left off.
  const active = (openedId && sessions?.find((s) => s.id === openedId)) || sessions?.[0]

  if (showHistory) {
    return (
      <div className="flex h-full min-h-0 flex-col">
        <SessionHistory
          projectId={projectId}
          activeSessionId={active?.id}
          creating={createSession.isPending}
          onBack={() => setShowHistory(false)}
          onNewChat={() => createSession.mutate(undefined)}
          onPick={(id) => {
            setActiveSession(projectId, id)
            setShowHistory(false)
          }}
        />
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-[35px] shrink-0 items-center gap-1 border-b border-chrome-border px-2">
        <div className="flex min-w-0 flex-1 items-center gap-1.5">
          <span data-testid="active-session-name" className="truncate text-[13px] font-medium">
            {active?.name ?? "No session"}
          </span>
          {active?.pending_run && <RunStatusDot status={active.pending_run.status as RunStatus} />}
        </div>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Session history"
          onClick={() => setShowHistory(true)}
        >
          <History className="size-4" />
        </Button>
        <Button
          size="sm"
          onClick={() => createSession.mutate(undefined)}
          disabled={createSession.isPending}
        >
          New chat
        </Button>
      </div>
      {active ? (
        <ChatPane key={active.id} sessionId={active.id} projectId={projectId} />
      ) : (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 px-4 text-center">
          <Sparkles className="size-6 text-muted-foreground" />
          <p className="text-[13px] text-muted-foreground">
            Ask about this project's networks, or have a report written.
          </p>
          <Button size="sm" onClick={() => createSession.mutate(undefined)}>
            Start a session
          </Button>
        </div>
      )}
    </div>
  )
}
