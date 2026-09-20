import { ArrowLeft, CircleStop, Workflow } from "lucide-react"
import { useEffect } from "react"
import { Conversation, ConversationContent } from "@/components/ai-elements/conversation"
import { IconButton } from "@/components/icon-button"
import { ApiError } from "@/lib/api/client"
import { useAgentSession, useCancelAgentSession } from "@/lib/api/queries"
import { formatClock, formatDuration } from "@/lib/format"
import { useTick } from "@/lib/use-tick"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { ChatMessage } from "./ChatMessage"
import { useSubagentTurn } from "./subagent"
import { toTurnView } from "./turn"

/** Compact token count, e.g. 175,983 -> 175k. Under 1000 stays exact. */
function compactTokens(n: number): string {
  return n < 1000 ? String(n) : `${Math.floor(n / 1000)}k`
}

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
  const turn = useSubagentTurn(sessionId)
  useTick(turn.phase === "running")

  // The parent may have been deleted (cascading the child with it) between
  // opening the pointer and this session's own fetch resolving.
  useEffect(() => {
    if (child.error instanceof ApiError && child.error.status === 404) closeSubagent(projectId)
  }, [child.error, projectId, closeSubagent])

  if (!child.data) return null

  const depthTwo = !!parent.data?.subagent_name
  const parentName = parent.data?.name ?? "the parent"
  const goBack = () => {
    if (depthTwo && parent.data) openSubagent(projectId, parent.data.id)
    else closeSubagent(projectId)
  }

  const final = turn.messages?.findLast((m) => m.role === "assistant" && m.completed_at != null)
  const requests = turn.envelope?.requests ?? 0
  const tokens = (turn.envelope?.input_tokens ?? 0) + (turn.envelope?.output_tokens ?? 0)

  const persisted = (turn.messages ?? []).filter((m) => m.id !== turn.liveMessageId)
  const label = child.data.subagent_name ?? undefined

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="flex items-center gap-2 border-b px-4 py-2">
        <IconButton label="Back" onClick={goBack}>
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
              view={toTurnView(
                m,
                sessionId,
                i === persisted.length - 1 && turn.phase === "failed"
                  ? (turn.envelope?.error ?? undefined)
                  : undefined,
              )}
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
                status: "streaming",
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
