/**
 * The assistant as a side panel of a project workspace. Same chat as the global
 * page, but every session it opens or starts belongs to this project, which is
 * also what the agent is allowed to reach. The open session lives in the layout
 * store, so each project comes back to the one it was left on. The panel swaps
 * between the conversation, a full session-history view, and the context view
 * (the files the session's agent has read and written). The context view sits
 * over a still-mounted chat, so a turn streaming underneath is not cut off.
 * `fill` distinguishes the wide, editor-less presentation from the narrow side
 * pane. The header looks the same in both. There is no eager session. An empty
 * project shows the new-chat composer directly, and the session is created on
 * the first message.
 */
import { useEffect, useState } from "react"
import { useNavigate } from "react-router"
import { ChartColumn, FolderOpen, History, Settings } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { IconButton } from "@/components/icon-button"
import { ChatPane } from "./ChatPane"
import { NewChatComposer } from "./NewChatComposer"
import { SessionHistory } from "./SessionHistory"
import { useOpenInProject } from "@/lib/open"
import { RunStatusDot } from "@/components/run-status"
import type { RunStatus } from "@/lib/api/client"
import { projectFilterQ, useAgentSessions, useProject } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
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
  // startingNew reaches the empty composer, since clearing the opened pointer
  // alone would fall back to the latest session. pendingMessage carries the first
  // message to the pane the created session mounts.
  const [startingNew, setStartingNew] = useState(false)
  const [pendingMessage, setPendingMessage] = useState<string | null>(null)
  const { data: project } = useProject(projectId)
  // A viewer may read every session in the project but starts none of their own.
  const canStartSession = !project || canEdit(project.effective_role)
  const { data: sessions } = useAgentSessions(
    projectFilterQ(projectId),
    agent === "ready" && mode !== "loading",
  )

  // A just-created session is set as opened before the invalidated list has
  // refetched it. Once it lands, drop the starting-new flag so a later deletion
  // of it falls back to the latest session as usual.
  useEffect(() => {
    if (startingNew && openedId && sessions?.some((s) => s.id === openedId)) setStartingNew(false)
  }, [startingNew, openedId, sessions])

  if (mode === "loading") return null

  // Say what is missing in the panel's slot, so the surface exists before any key does.
  if (agent !== "ready") {
    return (
      <div className="flex h-full min-h-0 flex-col">
        <Empty className="border-0">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <Settings />
            </EmptyMedia>
            {agent === "unconfigured" ? (
              <>
                <EmptyTitle>The assistant needs a model and API key</EmptyTitle>
                <EmptyDescription>
                  Add one in settings to start chatting.
                  {deploymentMode === "server" &&
                    " Or ask your admin to configure it for the instance."}
                </EmptyDescription>
              </>
            ) : (
              <>
                <EmptyTitle>Assistant unavailable</EmptyTitle>
                <EmptyDescription>
                  The assistant is not configured on this instance. Contact your admin.
                </EmptyDescription>
              </>
            )}
          </EmptyHeader>
          {agent === "unconfigured" && (
            <EmptyContent>
              <Button size="sm" onClick={() => navigate("/settings")}>
                Open settings
              </Button>
            </EmptyContent>
          )}
        </Empty>
      </div>
    )
  }

  // Nothing remembered, or a remembered session that has since been deleted,
  // lands on the most recently touched one, which is where the reader left off.
  // A just-created session is opened before the refetched list carries it, so
  // suppress the latest-session fallback while starting new until it lands, or
  // the first message would stream into the previously open session.
  const opened = openedId ? sessions?.find((s) => s.id === openedId) : undefined
  const active = opened || (startingNew ? undefined : sessions?.[0])

  const startNewChat = () => {
    setStartingNew(true)
    setActiveSession(projectId, null)
  }

  if (showHistory) {
    return (
      <div className="flex h-full min-h-0 flex-col">
        <SessionHistory
          projectId={projectId}
          activeSessionId={active?.id}
          onBack={() => setShowHistory(false)}
          onNewChat={
            canStartSession
              ? () => {
                  setShowHistory(false)
                  startNewChat()
                }
              : undefined
          }
          onPick={(id) => {
            setActiveSession(projectId, id)
            setStartingNew(false)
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
        <IconButton
          label="Figures"
          hint="Every chart the assistant can draw, under production inputs"
          onClick={() => openInProject({ kind: "figures" })}
        >
          <ChartColumn className="size-4" />
        </IconButton>
        <IconButton label="Session history" onClick={() => setShowHistory(true)}>
          <History className="size-4" />
        </IconButton>
        {canStartSession && (
          <Button size="sm" variant="outline" onClick={startNewChat}>
            New chat
          </Button>
        )}
      </div>
      {active ? (
        <div className="flex min-h-0 flex-1 flex-col">
          <ChatPane
            key={active.id}
            sessionId={active.id}
            projectId={projectId}
            fill={fill}
            initialMessage={pendingMessage ?? undefined}
            onInitialSent={() => setPendingMessage(null)}
          />
        </div>
      ) : (
        <NewChatComposer
          projectId={projectId}
          onStarted={(id, msg) => {
            // Keep startingNew set until the created session lands in the list;
            // the effect above clears it, and `opened` shows it the moment it does.
            setActiveSession(projectId, id)
            setPendingMessage(msg)
          }}
        />
      )}
    </div>
  )
}
