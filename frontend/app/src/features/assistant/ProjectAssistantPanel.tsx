/**
 * The assistant as a side panel of a project workspace. Same chat as the global
 * page, but every session it opens or starts belongs to this project, which is
 * also what the agent is allowed to reach. The open session lives in the layout
 * store, so each project comes back to the one it was left on. The panel swaps
 * between the conversation, a full session-history view, and the context view
 * (the files the session's agent has read and written). The context view sits
 * over a still-mounted chat, so a turn streaming underneath is not cut off.
 * `fill` distinguishes the wide, editor-less presentation from the narrow side
 * pane. The header looks the same in both.
 */
import { useState } from "react"
import { useNavigate } from "react-router"
import { FolderOpen, History, Sparkles } from "lucide-react"
import { Button } from "@/components/ui/button"
import { IconButton } from "@/components/icon-button"
import { ChatPane } from "./ChatPane"
import { SessionHistory } from "./SessionHistory"
import { useOpenInProject } from "@/lib/open"
import { RunStatusDot } from "@/components/run-status"
import type { RunStatus } from "@/lib/api/client"
import { projectFilterQ, useAgentSessions, useCreateAgentSession, useProject } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

export default function ProjectAssistantPanel({
  projectId,
  fill,
}: {
  projectId: string
  fill?: boolean
}) {
  const { agent, mode, deploymentMode } = useAuth()
  const navigate = useNavigate()
  const openedId = useWorkspaceLayout((s) => s.activeSessions[projectId])
  const setActiveSession = useWorkspaceLayout((s) => s.setActiveSession)
  const [showHistory, setShowHistory] = useState(false)
  const openInProject = useOpenInProject(projectId)
  const { data: project } = useProject(projectId)
  // A viewer may read every session in the project but starts none of their own.
  const canStartSession = !project || canEdit(project.effective_role)
  const { data: sessions } = useAgentSessions(
    projectFilterQ(projectId),
    agent === "ready" && mode !== "loading",
  )
  const createSession = useCreateAgentSession({
    projectId,
    onCreated: (session) => {
      setActiveSession(projectId, session.id)
      setShowHistory(false)
    },
  })

  if (mode === "loading") return null

  // Say what is missing in the panel's slot, so the surface exists before any key does.
  if (agent !== "ready") {
    return (
      <div className="flex h-full min-h-0 flex-col">
        <div
          className={cn(
            "flex flex-1 flex-col justify-center gap-3 px-4",
            fill ? "items-center text-center" : "items-start",
          )}
        >
          <Sparkles className="size-6 text-muted-foreground" />
          {agent === "unconfigured" ? (
            <>
              <p className="text-panel text-muted-foreground">
                The assistant needs a model and API key.
                {deploymentMode === "server" &&
                  " Or ask your admin to configure it for the instance."}
              </p>
              <Button size="sm" onClick={() => navigate("/settings")}>
                Open settings
              </Button>
            </>
          ) : (
            <p className="text-panel text-muted-foreground">
              The assistant is not configured on this instance. Contact your admin.
            </p>
          )}
        </div>
      </div>
    )
  }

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
          onNewChat={canStartSession ? () => createSession.mutate(undefined) : undefined}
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
      <div className="flex h-9 shrink-0 items-center gap-1 border-b border-chrome-border px-2">
        <div className="flex min-w-0 flex-1 items-center gap-1.5">
          <span data-testid="active-session-name" className="truncate text-panel font-medium">
            {active?.name ?? "No session"}
          </span>
          {active?.pending_run && <RunStatusDot status={active.pending_run.status as RunStatus} />}
        </div>
        {active && (
          <IconButton label="Context" hint="The files this session read and wrote" onClick={() => openInProject({ kind: "context", sessionId: active.id })}>
            <FolderOpen className="size-4" />
          </IconButton>
        )}
        <IconButton label="Session history" onClick={() => setShowHistory(true)}>
          <History className="size-4" />
        </IconButton>
        {canStartSession && (
          <Button
            size="sm"
            variant="outline"
            onClick={() => createSession.mutate(undefined)}
            disabled={createSession.isPending}
          >
            Start chat
          </Button>
        )}
      </div>
      {active ? (
        <div className="flex min-h-0 flex-1 flex-col">
          <ChatPane key={active.id} sessionId={active.id} projectId={projectId} fill={fill} />
        </div>
      ) : (
        <div
          className={cn(
            "flex flex-1 flex-col justify-center gap-3 px-4",
            fill ? "items-center text-center" : "items-start",
          )}
        >
          <Sparkles className="size-6 text-muted-foreground" />
          <p className="text-panel text-muted-foreground">
            Ask about this project's networks, or have a report written.
          </p>
          {canStartSession && (
            <Button size="sm" onClick={() => createSession.mutate(undefined)}>
              Start chat
            </Button>
          )}
        </div>
      )}
    </div>
  )
}
