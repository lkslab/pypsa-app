import { useQueryClient } from "@tanstack/react-query"
import { Loader2 } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import { Link } from "react-router"
import { Conversation, ConversationContent } from "@/components/ai-elements/conversation"
import { PromptInput } from "@/components/ai-elements/prompt-input"
import { RunChip } from "@/features/runs"
import { Button } from "@/components/ui/button"
import { Kbd } from "@/components/ui/kbd"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { ChatMessage } from "./ChatMessage"
import { partsText, type TurnView } from "./turn"
import { SUGGESTIONS } from "./suggestions"
import { type AgentTurnStatus, useAgentTurn } from "@/lib/api/agent-stream"
import type { AgentMessageResponse } from "@/lib/api/client"
import {
  isTerminalRun,
  useActiveRunSummaries,
  useAgentMessages,
  useAgentSessions,
  useCancelAgentSession,
  useSendAgentMessage,
  useUpdateAgentSession,
  projectFilterQ,
} from "@/lib/api/queries"
import { KEYS } from "@/lib/keys"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"
import { openTab } from "@/stores/tabs"

// The server commits the resume turn a beat after the run flips terminal, and
// neither the messages nor the sessions query polls on its own, so after a settle
// we poll for the streaming message for a bounded window then give up.
const RESUME_POLL_INTERVAL_MS = 1500
const RESUME_POLL_ATTEMPTS = 12

/**
 * One conversation. The turns so far, the turn in flight, and the composer.
 * A project id only says which session list this pane reads from, so the
 * project panel shares the cache entry it already filled.
 */
export function ChatPane({
  sessionId,
  projectId,
  fill,
}: {
  sessionId: string
  projectId?: string
  fill?: boolean
}) {
  const qc = useQueryClient()
  const { data: messages, refetch, isLoading } = useAgentMessages(sessionId)
  const { data: sessions } = useAgentSessions(projectId ? projectFilterQ(projectId) : undefined)
  const send = useSendAgentMessage(sessionId)
  const cancel = useCancelAgentSession(sessionId)
  const [liveMessageId, setLiveMessageId] = useState<string | null>(null)
  const turn = useAgentTurn(sessionId, liveMessageId)
  const activeRuns = useActiveRunSummaries()
  const pendingRun = sessions?.find((s) => s.id === sessionId)?.pending_run ?? null
  // Fired-once guard so a settled run invalidates exactly once, and a run seen
  // live so its later absence reads as "finished" rather than "not yet listed".
  const handledRunRef = useRef<Set<string>>(new Set())
  const seenActiveRef = useRef<Set<string>>(new Set())
  const runRefCountRef = useRef(0)
  const changeCardCountRef = useRef(0)
  const [awaitingResume, setAwaitingResume] = useState(false)
  const [input, setInput] = useState("")
  // Ids the client has already seen through to a terminal state. A message can
  // stay "streaming" in a stale refetch (e.g. an orphaned turn the server hasn't
  // healed yet), so without this the resume effect below would re-arm the same
  // id forever, opening a fresh EventSource on every render.
  const finishedRef = useRef<Set<string>>(new Set())
  // The server stores that a turn failed but not why, so the handover to the
  // refetched message would drop back to the generic line. Keep the stream's own
  // wording by message id for as long as the page lives.
  const liveErrorsRef = useRef<Map<string, string>>(new Map())

  // A streaming message may already exist after a reload, so resume its stream,
  // unless this client already ran that id to a terminal state this session.
  useEffect(() => {
    const streaming = messages?.find(
      (m) => m.status === "streaming" && !finishedRef.current.has(m.id),
    )
    if (streaming && !liveMessageId) setLiveMessageId(streaming.id)
  }, [messages, liveMessageId])

  // Hand a finished turn over to its persisted message. The id guards on entry and
  // on clear stop a second refetch and keep a send that lands mid-refetch armed.
  useEffect(() => {
    if (!liveMessageId) return
    if (turn.status !== "done" && turn.status !== "error" && turn.status !== "cancelled") return
    finishedRef.current.add(liveMessageId)
    if (turn.error) liveErrorsRef.current.set(liveMessageId, turn.error)
    refetch().then(() => setLiveMessageId((cur) => (cur === liveMessageId ? null : cur)))
  }, [turn.status, turn.error, refetch, liveMessageId])

  // Live pickup: once the pending run settles (terminal in the active list, or
  // gone after being seen there), refresh messages so the resume effect above
  // arms the new streaming turn, and sessions so the waiting line clears.
  useEffect(() => {
    if (!pendingRun || activeRuns == null) return
    const id = pendingRun.run_id
    if (handledRunRef.current.has(id)) return
    const row = activeRuns.find((r) => r.id === id)
    if (row && !isTerminalRun(row.status)) {
      seenActiveRef.current.add(id)
      return
    }
    const terminal = row != null && isTerminalRun(row.status)
    const gone = row == null && seenActiveRef.current.has(id)
    if (!terminal && !gone) return
    handledRunRef.current.add(id)
    qc.invalidateQueries({ queryKey: ["agent-messages", sessionId] })
    qc.invalidateQueries({ queryKey: ["agent-sessions"] })
    setAwaitingResume(true)
  }, [pendingRun, activeRuns, qc, sessionId])

  // The settle above races the server's not-yet-committed resume turn, so poll
  // the messages until it arrives (the resume effect then arms it) or give up.
  useEffect(() => {
    if (!awaitingResume) return
    if (liveMessageId) {
      setAwaitingResume(false)
      return
    }
    let attempts = 0
    const timer = setInterval(() => {
      attempts += 1
      void refetch()
      if (attempts >= RESUME_POLL_ATTEMPTS) setAwaitingResume(false)
    }, RESUME_POLL_INTERVAL_MS)
    return () => clearInterval(timer)
  }, [awaitingResume, liveMessageId, refetch])

  // A run dispatched mid-turn should surface as a pending session at once, so the
  // waiting line and badges appear without waiting on the sessions poll.
  useEffect(() => {
    runRefCountRef.current = 0
    changeCardCountRef.current = 0
  }, [liveMessageId])
  useEffect(() => {
    const count = turn.parts.filter((p) => p.type === "run-ref").length
    if (count > runRefCountRef.current) {
      runRefCountRef.current = count
      qc.invalidateQueries({ queryKey: ["agent-sessions"] })
    }
  }, [turn.parts, qc])
  // A change card means the turn touched the tree, so the project's diff and
  // workdir views are stale and refetch.
  useEffect(() => {
    if (!projectId) return
    const count = turn.parts.filter((p) => p.type === "change-card").length
    if (count > changeCardCountRef.current) {
      changeCardCountRef.current = count
      qc.invalidateQueries({ queryKey: ["project", projectId, "diff"] })
      qc.invalidateQueries({ queryKey: ["project", projectId, "workdir"] })
    }
  }, [turn.parts, qc, projectId])

  const persisted = (messages ?? []).filter((m) => m.id !== liveMessageId)
  const streaming = liveMessageId !== null && turn.status === "streaming"
  // Never true while the history is still in flight, so a session with turns
  // never flashes the greeting before its messages have loaded.
  const fresh = !isLoading && persisted.length === 0 && !liveMessageId
  // Name comes from the polled shell list, so a run past its 50-row window shows
  // the generic label. ponytail: fine until sessions routinely outrun the window.
  const waitingRun = activeRuns?.find((r) => r.id === pendingRun?.run_id)
  const waitingName = waitingRun?.configfile ?? waitingRun?.workflow ?? "run"

  /** Sends one message and arms the stream of the turn it starts. */
  const startTurn = (content: string, onSent?: () => void) => {
    send.mutate(content, {
      onSuccess: (result) => {
        onSent?.()
        setLiveMessageId(result.message_id)
      },
    })
  }

  // Only a send that lands clears the composer, so a rejected one keeps the
  // text. The first message of a project session also opens its Context tab:
  // the chat has had the frame to itself so far, and from here on the tabs
  // beside it are where the work shows up.
  const openContext = fresh && !!projectId
  const submit = (content: string) =>
    startTurn(content, () => {
      setInput("")
      if (openContext) openTab({ kind: "context", sessionId })
    })

  /** Retry re-sends the message that produced the failed turn. It goes straight
   * to the mutation, leaving whatever is in the composer alone. */
  const retryFor = (index: number) => {
    const prior = persisted
      .slice(0, index)
      .reverse()
      .find((m) => m.role === "user")
    const content = partsText(prior?.parts.parts ?? []).trim()
    // A failed turn with no user message before it cannot be re-sent. The error
    // line still shows, only the Retry button drops out.
    if (!content) return undefined
    return () => startTurn(content)
  }

  // Retry an errored turn, or an interrupted one only when a user message sits
  // directly before it. A resume turn is preceded by an event, not a user turn,
  // and the resume machinery re-drives it once the row leaves "streaming", so a
  // manual retry there would double up.
  const retryHandler = (message: AgentMessageResponse, index: number) => {
    if (message.status === "error") return retryFor(index)
    if (message.status === "interrupted" && persisted[index - 1]?.role === "user")
      return retryFor(index)
    return undefined
  }

  const composer = (
    <PromptInput
      className="mx-auto w-full max-w-3xl"
      value={input}
      onChange={setInput}
      onSubmit={submit}
      status={streaming ? "streaming" : "ready"}
      onStop={() =>
        cancel.mutate(undefined, {
          onSuccess: (result) => {
            if (result.cancelled || !liveMessageId) return
            // The server no longer knows this turn, so its stream never
            // emits its own cancelled error. Refetch instead, the events
            // route already healed the message to interrupted.
            finishedRef.current.add(liveMessageId)
            setLiveMessageId(null)
            void refetch()
          },
        })
      }
      disabled={send.isPending}
      placeholder="Ask about your networks…"
      autoFocus={fill}
    />
  )

  // The greeting only ever renders once the wide pane's own history has loaded,
  // so a fresh mount never shows the centered layout for a session that turns
  // out to have turns.
  if (fill && fresh) {
    return (
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col items-stretch justify-center gap-6 px-6">
          <h2 className="text-center text-2xl font-semibold">Where would you like to start?</h2>
          <p className="text-center text-sm text-muted-foreground">
            Ask about this project&apos;s networks, or have a report written.
          </p>
          {composer}
          <OpenerChips onPick={setInput} className="justify-center" />
          <ModelPicker sessionId={sessionId} projectId={projectId} />
          <div className="flex flex-wrap items-center justify-center gap-1.5 text-center text-xs text-muted-foreground">
            <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
              <span>Open a network from the sidebar to work beside the chat</span>
              <span aria-hidden="true">·</span>
            </span>
            <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
              <Kbd>{KEYS.palette}</Kbd>
              command palette
              <span aria-hidden="true">·</span>
            </span>
            <Button variant="link" render={<Link to="/networks" />}>
              Browse networks
            </Button>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <Conversation>
        <ConversationContent className="mx-auto w-full max-w-3xl gap-4 px-6 py-6">
          {fresh && <SessionOpeners onPick={setInput} />}
          {persisted.map((m, i) => (
            <ChatMessage
              key={m.id}
              view={toTurnView(m, sessionId, liveErrorsRef.current.get(m.id))}
              onRetry={retryHandler(m, i)}
              isLast={!liveMessageId && i === persisted.length - 1}
            />
          ))}
          {liveMessageId && (
            <ChatMessage
              view={{
                id: liveMessageId,
                sessionId,
                role: "assistant",
                parts: turn.parts,
                status: liveStatus(turn.status),
                usage: turn.usage,
                error: turn.error,
              }}
              isLast
            />
          )}
        </ConversationContent>
      </Conversation>
      <div className="px-6 pb-4">
        {pendingRun && !streaming && (
          <div className="mx-auto flex w-full max-w-3xl items-center gap-2 pb-2 text-xs text-muted-foreground">
            <Loader2 className="size-3.5 shrink-0 animate-spin" />
            <span>Waiting for run to finish — will resume automatically</span>
            <RunChip runId={pendingRun.run_id} name={waitingName} />
          </div>
        )}
        {composer}
        <ModelPicker sessionId={sessionId} projectId={projectId} />
      </div>
    </div>
  )
}

function toTurnView(message: AgentMessageResponse, sessionId: string, error?: string): TurnView {
  const { input_tokens, output_tokens, cache_read_tokens, cache_write_tokens } = message
  return {
    id: message.id,
    sessionId,
    role: message.role,
    parts: message.parts.parts ?? [],
    status: message.status,
    createdAt: message.created_at,
    error,
    usage:
      input_tokens != null && output_tokens != null
        ? {
            input_tokens,
            output_tokens,
            cache_read_tokens: cache_read_tokens ?? 0,
            cache_write_tokens: cache_write_tokens ?? 0,
          }
        : null,
  }
}

/** Maps the stream's status values onto the ones a rendered turn uses. */
function liveStatus(status: AgentTurnStatus): TurnView["status"] {
  if (status === "error") return "error"
  if (status === "cancelled") return "cancelled"
  if (status === "done") return "complete"
  return "streaming"
}

/** The suggestion buttons alone, shared between the side-pane greeting and the
 * wide empty-session layout, which supplies its own heading instead. */
function OpenerChips({
  onPick,
  className,
}: {
  onPick: (text: string) => void
  className?: string
}) {
  return (
    <div className={cn("flex flex-wrap gap-2", className)}>
      {SUGGESTIONS.map((s) => (
        <button
          key={s}
          type="button"
          className="rounded-full border border-border px-3 py-1.5 text-xs hover:bg-list-item-hover max-md:min-h-11"
          onClick={() => onPick(s)}
        >
          {s}
        </button>
      ))}
    </div>
  )
}

/** What a new session opens with, inside the log. Picking one only loads the
 * composer, the reader still decides whether to send it. */
function SessionOpeners({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="flex flex-col gap-3 py-8">
      <p className="text-sm text-muted-foreground">Where would you like to start?</p>
      <OpenerChips onPick={onPick} />
    </div>
  )
}

/** The session's model, shown with the composer. A single configured model
 * renders as a plain label, two or more become a picker. Selecting the default
 * stores null, so the session follows a later change of the instance default. */
function ModelPicker({ sessionId, projectId }: { sessionId: string; projectId?: string }) {
  const { agentModels } = useAuth()
  const { data: sessions } = useAgentSessions(projectId ? projectFilterQ(projectId) : undefined)
  const updateSession = useUpdateAgentSession(sessionId)
  const current = sessions?.find((s) => s.id === sessionId)?.model ?? agentModels[0]
  if (!current) return null
  return (
    <div className="mx-auto flex w-full max-w-3xl items-center justify-end pt-1.5">
      {agentModels.length < 2 ? (
        <span className="px-2 text-xs text-muted-foreground">{current}</span>
      ) : (
        <Select
          value={current}
          onValueChange={(m) => updateSession.mutate({ model: m === agentModels[0] ? null : m })}
        >
          <SelectTrigger size="sm" className="w-56 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {agentModels.map((m) => (
              <SelectItem key={m} value={m}>
                {m}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </div>
  )
}
