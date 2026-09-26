import { ArrowLeft, CircleStop, Workflow } from "lucide-react"
import { useEffect } from "react"
import { Conversation, ConversationContent } from "./ai-elements/conversation"
import { IconButton } from "@/components/icon-button"
import { useAgentSession, useCancelAgentSession } from "@/lib/api/queries"
import { compactTokens, formatClock, formatDuration } from "@/lib/format"
import { useTick } from "@/lib/use-tick"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { ChatMessage } from "./ChatMessage"
import { useSubagentTurn } from "./subagent"
import { liveStatus, useCachedTurnViews } from "./turn"

/**
 * The read-only transcript of a dispatched child session, replacing the whole
 * assistant panel while a child pointer is set. Mirrors ChatPane's live/persisted
 * handover for the body, but carries no composer, monitor card or retry
 * handlers - the child's turn is already spoken for.
 */
export function SubagentView({ sessionId, projectId }: { sessionId: string; projectId: string }) {
  const openSubagent = useWorkspaceLayout((s) => s.openSubagent)
  const closeSubagent = useWorkspaceLayout((s) => s.closeSubagent)
  const child = useAgentSession(sessionId)
  const parent = useAgentSession(child.data?.parent_session_id ?? undefined)
  const cancel = useCancelAgentSession(sessionId)
  const turn = useSubagentTurn(sessionId, { sessionId, projectId })
  useTick(turn.phase === "running")

  // The parent may have been deleted (cascading the child with it) between
  // opening the pointer and this session's own fetch resolving - a 404. Any
  // other failure of either the session or the messages fetch closes the
  // pointer too, rather than leaving a blank panel with no Back button once
  // retries are exhausted.
  useEffect(() => {
    if (child.isError || turn.messagesError) closeSubagent(projectId)
  }, [child.isError, turn.messagesError, projectId, closeSubagent])

  const persisted = (turn.messages ?? []).filter((m) => m.id !== turn.liveMessageId)
  // Keeps each persisted message's TurnView identity stable across the ~100ms
  // stream flush ticks, so the memoized ChatMessage below only re-renders the
  // live turn. Called unconditionally, ahead of the fetch-gate return below.
  const views = useCachedTurnViews(persisted, sessionId, (_m, i) =>
    i === persisted.length - 1 && turn.phase === "failed" ? (turn.envelope?.error ?? undefined) : undefined,
  )

  // Gate on both fetches: between the session resolving and the messages
  // fetch answering, phase would read "finished" with no messages yet and
  // flash a 0 requests / 0 tokens line.
  if (!child.data || !turn.messages) return null

  const depthTwo = !!parent.data?.subagent_name
  const parentName = parent.data?.name ?? "the parent"
  const goBack = () => {
    if (depthTwo && parent.data) openSubagent(projectId, parent.data.id)
    else closeSubagent(projectId)
  }

  const final = turn.messages?.findLast((m) => m.role === "assistant" && m.completed_at != null)
  const requests = turn.envelope?.requests ?? 0
  const tokens = (turn.envelope?.input_tokens ?? 0) + (turn.envelope?.output_tokens ?? 0)

  const label = child.data.subagent_name ?? undefined

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="flex items-center gap-2 border-b px-4 py-2">
        <IconButton label="Back" onClick={goBack} disabled={parent.isLoading}>
          <ArrowLeft />
        </IconButton>
        <Workflow className="size-4 shrink-0 text-muted-foreground" />
        {depthTwo && parent.data && (
          <>
            <button
              type="button"
              onClick={() => openSubagent(projectId, parent.data.id)}
              className="text-sm text-muted-foreground hover:underline"
            >
              {parent.data.name}
            </button>
            <span className="text-sm text-muted-foreground">/</span>
          </>
        )}
        <span className="text-sm font-medium">{child.data.name}</span>
        <span className="text-xs text-muted-foreground">from {parentName}</span>
        <div className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">
          {turn.phase === "running" ? (
            <>
              <span className="tabular-nums">{formatClock(child.data.created_at)}</span>
              <IconButton label="Stop" onClick={() => cancel.mutate()}>
                <CircleStop />
              </IconButton>
            </>
          ) : (
            <>
              <span className="tabular-nums">
                {formatDuration(child.data.created_at, final?.completed_at)}
              </span>
              <span>
                {requests} requests / {compactTokens(tokens)} tokens
              </span>
            </>
          )}
        </div>
      </div>
      <Conversation>
        <ConversationContent className="mx-auto w-full max-w-3xl gap-4 px-6 py-6">
          {persisted.map((m, i) => (
            <ChatMessage
              key={m.id}
              view={views[i]}
              label={label}
              isLast={!turn.liveMessageId && i === persisted.length - 1}
            />
          ))}
          {turn.liveMessageId && (
            <ChatMessage
              key={turn.liveMessageId}
              view={{
                id: turn.liveMessageId,
                sessionId,
                role: "assistant",
                parts: turn.liveParts,
                status: liveStatus(turn.status),
                error: turn.error,
              }}
              label={label}
              isLast
            />
          )}
        </ConversationContent>
      </Conversation>
      <div className="px-6 pb-4 text-center text-xs text-muted-foreground">
        Read-only transcript. The brief was delivered to {parentName}.
      </div>
    </div>
  )
}
