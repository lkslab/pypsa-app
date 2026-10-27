/**
 * The assistant as a side panel of a project workspace. Every session it opens
 * or starts belongs to this project, which is also what the agent is allowed to
 * reach. The open session lives in the layout
 * store, so each project comes back to the one it was left on, and a write-back
 * effect keeps that pointer naming whatever session is actually on screen, so an
 * outside reader (the command palette) can tell which one is open.
 * `fill` distinguishes the wide, editor-less presentation from the narrow side
 * pane. There is no eager session. An empty project shows the new-chat composer
 * directly, and the session is created on the first message. `requestNewChat`
 * lets an outside trigger open that composer directly. A project born from the
 * zero-projects landing composer arrives with its first session already made.
 * This panel adopts that session and its pending message from
 * `first-chat-handoff.ts` on mount instead of starting its own empty
 * composer. The header's Context and Figures buttons open the session's
 * context view (the files its agent read and wrote) and the figure gallery as
 * workspace tabs, so the chat stays mounted.
 */
import { useCallback, useEffect, useState } from "react"
import { useNavigate } from "react-router"
import { ChartLine, Ellipsis, FolderOpen, Loader2, Pencil, Plus, Settings, Trash2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { IconButton } from "@/components/icon-button"
import { RenameInput } from "@/components/rename-input"
import { ChatHistoryPopover } from "./ChatHistoryPopover"
import { ChatPane } from "./ChatPane"
import { NewChatComposer } from "./NewChatComposer"
import { useChatMessageIntent } from "./chat-intents"
import { useNewChatIntent } from "./new-chat"
import { useOpenInProject } from "@/lib/open"
import { RunStatusDot } from "@/components/run-status"
import {
  createAgentSession,
  projectFilterQ,
  showApiError,
  useAgentSession,
  useAgentSessions,
  useProject,
  useUpdateAgentSession,
  type OutgoingMessage,
} from "@/lib/api/queries"
import { modelsTarget } from "@/lib/model-names"
import { canEdit } from "@/lib/roles"
import { openSettings, showDialog } from "@/stores/dialogs"
import { useAuth } from "@/stores/auth"
import { useFirstChatHandoff } from "@/stores/first-chat-handoff"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

export default function ProjectAssistantPanel({
  projectId,
  fill,
}: {
  projectId: string
  fill?: boolean
}) {
  const { agent, mode, deploymentMode, canConfigureModels } = useAuth()
  const navigate = useNavigate()
  const openedId = useWorkspaceLayout((s) => s.activeSessions[projectId])
  const setActiveSession = useWorkspaceLayout((s) => s.setActiveSession)
  const openInProject = useOpenInProject(projectId)
  const intentProjectId = useNewChatIntent((s) => s.projectId)
  const clearNewChatIntent = useNewChatIntent((s) => s.clear)
  const firstChatHandoff = useFirstChatHandoff((s) => s.handoff)
  const clearFirstChatHandoff = useFirstChatHandoff((s) => s.clear)
  // startingNew reaches the empty composer, since clearing the opened pointer
  // alone would fall back to the latest session. pendingMessage carries the first
  // message to the pane the created session mounts.
  const [startingNew, setStartingNew] = useState(false)
  const [pendingMessage, setPendingMessage] = useState<OutgoingMessage | null>(null)
  const [renaming, setRenaming] = useState(false)
  const { data: project } = useProject(projectId)
  // A viewer may read every session in the project but starts none of their own.
  const canStartSession = !project || canEdit(project.effective_role)
  const { data: sessions } = useAgentSessions(
    projectFilterQ(projectId),
    mode !== "loading",
  )

  // Nothing remembered, or a remembered session that has since been deleted,
  // lands on the most recently touched one, which is where the reader left off.
  // A just-created session is opened before the refetched list carries it, so
  // suppress the latest-session fallback while starting new until it lands, or
  // the first message would stream into the previously open session.
  const opened = openedId ? sessions?.find((s) => s.id === openedId) : undefined
  const active = opened || (startingNew ? undefined : sessions?.[0])
  const renameSession = useUpdateAgentSession(active?.id ?? "")
  // The active session's own detail - the same query ChatPane polls below, so
  // this costs no extra request - rather than the list item: only the detail
  // poll picks up a monitor arming or settling mid-turn and a title the
  // assistant assigns after the first message, and the list itself is no
  // longer invalidated on either. The list stays the history popover's own
  // source, and the picked session's id/name fall back to the list item while
  // the detail hasn't loaded yet.
  const { data: activeSession } = useAgentSession(active?.id)
  const activeName = activeSession?.name ?? active?.name
  const activeMonitors = activeSession?.monitors ?? []
  const activeRunMonitor = activeMonitors.find((m) => m.kind === "run")
  const activeRunStatus = activeRunMonitor?.run_status
  const hasTaskMonitor = activeMonitors.some((m) => m.kind === "task")

  const startNewChat = useCallback(() => {
    setStartingNew(true)
    setActiveSession(projectId, null)
  }, [projectId, setActiveSession])

  // A just-created session is set as opened before the invalidated list has
  // refetched it. Once it lands, drop the starting-new flag so a later deletion
  // of it falls back to the latest session as usual.
  useEffect(() => {
    if (startingNew && openedId && sessions?.some((s) => s.id === openedId)) setStartingNew(false)
  }, [startingNew, openedId, sessions])

  // Keeps the layout store's pointer naming whatever session is actually on
  // screen, so an outside reader (the command palette) can tell which one is
  // open even when it was reached by falling back to the latest session rather
  // than by an explicit pick. Never fires while starting a new chat, since
  // active is undefined until the created session lands.
  useEffect(() => {
    if (active && active.id !== openedId) setActiveSession(projectId, active.id)
  }, [active, openedId, projectId, setActiveSession])

  // An outside trigger (e.g. the palette's New chat action) asks this panel to
  // open its empty composer. Only the panel for the requested project reacts,
  // and only if the reader is allowed to start one.
  useEffect(() => {
    if (intentProjectId === projectId) {
      clearNewChatIntent()
      if (canStartSession) startNewChat()
    }
  }, [intentProjectId, projectId, canStartSession, clearNewChatIntent, startNewChat])

  // A message handed in from outside the chat (a Results board's Adjust
  // prompt). Into the open session it goes as a queued turn; a project with
  // no session yet gets one made first, and the message then rides the same
  // pending-message path a composer send uses. Waits for the session list,
  // so a session that exists is never shadowed by a fresh one.
  const chatIntent = useChatMessageIntent((s) => s.intent)
  const clearChatIntent = useChatMessageIntent((s) => s.clear)
  const [queuedMessage, setQueuedMessage] = useState<OutgoingMessage | null>(null)
  useEffect(() => {
    if (chatIntent?.projectId !== projectId || !sessions) return
    clearChatIntent()
    if (!canStartSession) return
    const message: OutgoingMessage = { content: chatIntent.message }
    if (active) {
      setQueuedMessage(message)
      return
    }
    void createAgentSession(projectId).then((created) => {
      setActiveSession(projectId, created.id)
      setPendingMessage(message)
    }, showApiError)
  }, [chatIntent, projectId, sessions, canStartSession, active, clearChatIntent, setActiveSession])

  // The zero-projects landing composer already created this project's first
  // session before this panel existed to hold it. Pick it up once, matched by
  // project id so a handoff meant for a different project (or a stale one left
  // over from an abandoned navigation) is never adopted here.
  useEffect(() => {
    if (firstChatHandoff?.projectId === projectId) {
      setActiveSession(projectId, firstChatHandoff.sessionId)
      setPendingMessage(firstChatHandoff.message)
      clearFirstChatHandoff()
    }
  }, [firstChatHandoff, projectId, setActiveSession, clearFirstChatHandoff])

  if (mode === "loading") return null

  // Say what is missing in the panel's slot, so the surface exists before any key does.
  // An unconfigured instance with existing chats keeps them readable: ChatPane
  // disables its composer and points at the model settings itself.
  if (agent === "unconfigured" && !sessions?.length) {
    return (
      <div className="flex h-full min-h-0 flex-col">
        <Empty className="border-0">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <Settings />
            </EmptyMedia>
            {canConfigureModels ? (
              <>
                <EmptyTitle>Configure a model</EmptyTitle>
                <EmptyDescription>Enable a model to start chatting.</EmptyDescription>
              </>
            ) : (
              <>
                <EmptyTitle>Assistant not configured</EmptyTitle>
                <EmptyDescription>Ask your admin to enable a model.</EmptyDescription>
              </>
            )}
          </EmptyHeader>
          {canConfigureModels && (
            <EmptyContent>
              <Button
                size="sm"
                onClick={() => {
                  const target = modelsTarget(deploymentMode)
                  if (target.kind === "dialog") openSettings(target.section)
                  else navigate(target.to)
                }}
              >
                Manage models
              </Button>
            </EmptyContent>
          )}
        </Empty>
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-center gap-1 border-b border-chrome-border px-2">
        <div className="flex min-w-0 flex-1 items-center gap-1.5">
          {active && renaming ? (
            <RenameInput
              key={active.id}
              initial={activeSession?.name ?? active.name}
              label="Session name"
              onDone={(value) => {
                setRenaming(false)
                const name = value?.trim()
                if (name && name !== (activeSession?.name ?? active.name)) renameSession.mutate({ name })
              }}
            />
          ) : (
            <ChatHistoryPopover
              sessions={sessions ?? []}
              activeId={active?.id}
              title={activeName ?? ((sessions?.length ?? 0) > 0 ? "New chat" : "No chats")}
              canEdit={canStartSession}
              onSelect={(id) => setActiveSession(projectId, id)}
            />
          )}
          {activeRunStatus ? (
            <RunStatusDot status={activeRunStatus} />
          ) : (
            (activeRunMonitor || hasTaskMonitor) && (
              <Loader2
                role="img"
                aria-label="Waiting"
                className="size-3.5 shrink-0 animate-spin text-muted-foreground"
              />
            )
          )}
        </div>
        {canStartSession && (
          <IconButton label="New chat" onClick={startNewChat}>
            <Plus className="size-4" />
          </IconButton>
        )}
        {active && (
          <IconButton
            label="Context"
            hint="The files this session read and wrote"
            onClick={() => openInProject({ kind: "context", sessionId: active.id })}
          >
            <FolderOpen className="size-4" />
          </IconButton>
        )}
        {active && (
          <IconButton
            label="Figure ranking"
            hint="How the figure ranker scored each plot, turn by turn"
            onClick={() => openInProject({ kind: "ranking", sessionId: active.id })}
          >
            <ChartLine className="size-4" />
          </IconButton>
        )}
        {canStartSession && active && (
          <DropdownMenu>
            <DropdownMenuTrigger render={<IconButton label="Chat menu" />}>
              <Ellipsis className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onClick={() => setRenaming(true)}>
                <Pencil className="size-4" />
                Rename
              </DropdownMenuItem>
              <DropdownMenuItem
                onClick={() =>
                  showDialog({
                    kind: "deleteSession",
                    id: active.id,
                    label: activeSession?.name ?? active.name,
                  })
                }
              >
                <Trash2 className="size-4" />
                Delete
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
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
            queuedMessage={queuedMessage ?? undefined}
            onQueuedSent={() => setQueuedMessage(null)}
          />
        </div>
      ) : (
        <NewChatComposer
          // The shell survives a project switch; keying remounts the composer so it reseeds from the new project's draft.
          key={projectId}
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
