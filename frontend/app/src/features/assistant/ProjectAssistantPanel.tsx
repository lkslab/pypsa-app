/**
 * The assistant as a side panel of a project workspace. Every session it opens
 * or starts belongs to this project, which is also what the agent is allowed to
 * reach. Each project's session choice lives in
 * `sessions.ts`: an id, the new-chat composer, or the latest session.
 * `fill` distinguishes the wide, editor-less presentation from the narrow side
 * pane. There is no eager session. An empty project shows the new-chat composer
 * directly, and the session is created on the first message. `requestNewChat`
 * lets an outside trigger open that composer. A `requestChatMessage` is taken
 * and sent by whichever surface is mounted, the chat pane or that composer.
 */
import { useState } from "react"
import { useNavigate } from "react-router"
import { Ellipsis, Loader2, Pencil, Plus, Settings, Trash2 } from "lucide-react"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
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
import { QueryBoundary } from "@/components/QueryBoundary"
import { IconButton } from "@/components/icon-button"
import { RenameInput } from "@/components/rename-input"
import { revealChartRef } from "@/features/boards"
import { ChatHistoryPopover } from "./ChatHistoryPopover"
import { ChatPane } from "./ChatPane"
import { NewChatComposer } from "./NewChatComposer"
import { RunStatusDot } from "@/components/run-status"
import { useProject, useSessionView, useUpdateAgentSession } from "@/lib/api/queries"
import { modelsTarget } from "@/lib/model-names"
import { canEdit } from "@/lib/roles"
import { openSettings, showDialog } from "@/stores/dialogs"
import { useAuth } from "@/stores/auth"
import { Skeleton } from "@/components/ui/skeleton"
import { useActiveSessions, useProjectSessions } from "./sessions"

/**
 * Boundary around every read of the panel, so a missing session is answered
 * here and never reaches the workspace boundary that removes the project.
 */
export default function ProjectAssistantPanel({
  projectId,
  fill,
}: {
  projectId: string
  fill?: boolean
}) {
  const choice = useActiveSessions((s) => s.activeSessions[projectId])
  return (
    <QueryBoundary
      resetKey={`${projectId}:${choice}`}
      className="min-h-0 flex-1"
      notFound={<SessionGone projectId={projectId} />}
    >
      <PanelBody projectId={projectId} fill={fill} />
    </QueryBoundary>
  )
}

function SessionGone({ projectId }: { projectId: string }) {
  const startNewChat = useActiveSessions((s) => s.startNewChat)
  return (
    <div className="flex h-full min-h-0 flex-col">
      <Empty className="border-0">
        <EmptyHeader>
          <EmptyTitle>This chat is no longer available</EmptyTitle>
          <EmptyDescription>It may have been deleted.</EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button size="sm" onClick={() => startNewChat(projectId)}>
            Start chat
          </Button>
        </EmptyContent>
      </Empty>
    </div>
  )
}

function PanelBody({ projectId, fill }: { projectId: string; fill?: boolean }) {
  const { agent, mode, modelManagement, pixiAvailable } = useAuth()
  const navigate = useNavigate()
  const setActiveSession = useActiveSessions((s) => s.setActiveSession)
  const startNewChat = useActiveSessions((s) => s.startNewChat)
  const [renaming, setRenaming] = useState(false)
  const { data: project } = useProject(projectId)
  // A viewer may read every session in the project but starts none of their own.
  const canStartSession = !project || canEdit(project.effective_role)
  const { sessions, activeId } = useProjectSessions(projectId)
  const active = sessions?.find((s) => s.id === activeId)
  const renameSession = useUpdateAgentSession(active?.id ?? "")
  // The stream-patched view carries the title and monitors without a refetch, so the name falls back to the list item only until it loads.
  const { data: view } = useSessionView(activeId ?? undefined, projectId, {
    onChartRef: revealChartRef,
  })
  const activeName = view?.name ?? active?.name
  const activeMonitors = view?.monitors ?? []
  const activeRunMonitor = activeMonitors.find((m) => m.kind === "run")
  const activeRunStatus = activeRunMonitor?.run_status
  const hasCloneMonitor = activeMonitors.some((m) => m.kind === "clone")

  if (mode === "loading") return null

  // Say what is missing in the panel's slot, so the surface exists before any key does.
  // An instance with existing chats keeps them readable: ChatPane disables its
  // composer and points at the model settings itself.
  const unconfigured = agent === "unconfigured"
  if ((unconfigured || !pixiAvailable) && !sessions?.length) {
    return (
      <div className="flex h-full min-h-0 flex-col">
        <Empty className="border-0">
          {unconfigured && (
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <Settings />
              </EmptyMedia>
              {modelManagement === "settings_dialog" ? (
                <>
                  <EmptyTitle>No model connected</EmptyTitle>
                  <EmptyDescription>Connect a model to start chatting.</EmptyDescription>
                </>
              ) : modelManagement ? (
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
          )}
          {unconfigured && modelManagement && (
            <EmptyContent>
              <Button
                size="sm"
                onClick={() => {
                  const target = modelsTarget(modelManagement)
                  if (target.kind === "dialog") openSettings(target.section)
                  else navigate(target.to)
                }}
              >
                {modelManagement === "settings_dialog" ? "Connect a model" : "Manage models"}
              </Button>
            </EmptyContent>
          )}
          {!pixiAvailable && (
            <EmptyContent>
              <Alert variant="destructive" className="text-left">
                <AlertTitle>pixi not found</AlertTitle>
                <AlertDescription>
                  The assistant needs pixi to run workflows.{" "}
                  <a href="https://pixi.sh/latest/installation/" target="_blank" rel="noreferrer">
                    Install pixi
                  </a>
                  , then restart the app.
                </AlertDescription>
              </Alert>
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
              initial={view?.name ?? active.name}
              label="Session name"
              onDone={(value) => {
                setRenaming(false)
                const name = value?.trim()
                if (name && name !== (view?.name ?? active.name)) renameSession.mutate({ name })
              }}
            />
          ) : (
            <ChatHistoryPopover
              sessions={sessions ?? []}
              activeId={active?.id}
              title={activeName ?? ((sessions?.length ?? 0) > 0 ? "Untitled chat" : "No chats")}
              canEdit={canStartSession}
              onSelect={(id) => setActiveSession(projectId, id)}
            />
          )}
          {activeRunStatus ? (
            <RunStatusDot status={activeRunStatus} />
          ) : (
            (activeRunMonitor || hasCloneMonitor) && (
              <Loader2
                role="img"
                aria-label="Waiting"
                className="size-3.5 shrink-0 animate-spin text-muted-foreground"
              />
            )
          )}
        </div>
        {canStartSession && (
          <IconButton label="Start chat" onClick={() => startNewChat(projectId)}>
            <Plus className="size-4" />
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
                    kind: "delete-session",
                    id: active.id,
                    label: view?.name ?? active.name,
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
      <QueryBoundary resetKey={activeId ?? projectId} className="min-h-0 flex-1">
        {activeId === undefined ? (
          <div className="flex flex-col gap-3 p-4" data-testid="panel-loading">
            <Skeleton className="h-4 w-48" />
            <Skeleton className="h-3 w-32 opacity-60" />
            <Skeleton className="h-3 w-56 opacity-40" />
          </div>
        ) : activeId ? (
          <ChatPane
            key={activeId}
            sessionId={activeId}
            projectId={projectId}
            view={view}
            fill={fill}
          />
        ) : (
          <NewChatComposer
            // The shell survives a project switch; keying remounts the composer so it reseeds from the new project's draft.
            key={projectId}
            projectId={projectId}
          />
        )}
      </QueryBoundary>
    </div>
  )
}
