import { useQueryClient } from "@tanstack/react-query"
import { Loader2 } from "lucide-react"
import type { KeyboardEvent } from "react"
import { useEffect, useMemo, useRef, useState } from "react"
import { Conversation, ConversationContent } from "@/components/ai-elements/conversation"
import { PromptInput } from "@/components/ai-elements/prompt-input"
import { RunChip } from "@/features/runs"
import { ChatMessage } from "./ChatMessage"
import { ModelPicker } from "./ModelPicker"
import { SlashMenu } from "./SlashMenu"
import { matchSlashCommands } from "./slash-commands"
import { partsText, type TurnView } from "./turn"
import { type AgentTurnStatus, useAgentTurn } from "@/lib/api/agent-stream"
import type { AgentMessageResponse, MonitorResponse } from "@/lib/api/client"
import {
  isTerminalRun,
  keys,
  useActivateSkill,
  useActiveRunSummaries,
  useAgentMessages,
  useAgentSessions,
  useCancelAgentSession,
  useSendAgentMessage,
  useUpdateAgentSession,
  projectFilterQ,
} from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"

// The server commits the resume turn a beat after the run flips terminal, and
// neither the messages nor the sessions query polls on its own, so after a settle
// we poll for the streaming message for a bounded window then give up.
const RESUME_POLL_INTERVAL_MS = 1500
const RESUME_POLL_ATTEMPTS = 12

/**
 * One conversation. The turns so far, the turn in flight, and the composer.
 * A project id only says which session list this pane reads from, so the
 * project panel shares the cache entry it already filled. An `initialMessage`
 * is the first message of a just-created session, sent once on mount then
 * cleared by the parent through `onInitialSent`.
 */
export function ChatPane({
  sessionId,
  projectId,
  fill,
  initialMessage,
  onInitialSent,
}: {
  sessionId: string
  projectId?: string
  fill?: boolean
  initialMessage?: string
  onInitialSent?: () => void
}) {
  const qc = useQueryClient()
  const { data: messages, refetch } = useAgentMessages(sessionId)
  const { data: sessions } = useAgentSessions(projectId ? projectFilterQ(projectId) : undefined)
  const send = useSendAgentMessage(sessionId)
  const cancel = useCancelAgentSession(sessionId)
  const updateSession = useUpdateAgentSession(sessionId)
  const activateSkill = useActivateSkill(sessionId)
  const { agentModels } = useAuth()
  // Selecting the default stores null, so the session follows a later change of
  // the instance default.
  const sessionModel = sessions?.find((s) => s.id === sessionId)?.model ?? agentModels[0]
  const activeSkill = sessions?.find((s) => s.id === sessionId)?.active_skill ?? null
  const [liveMessageId, setLiveMessageId] = useState<string | null>(null)
  const turn = useAgentTurn(sessionId, liveMessageId)
  const activeRuns = useActiveRunSummaries()
  const monitors = useMemo(
    () => sessions?.find((s) => s.id === sessionId)?.monitors ?? [],
    [sessions, sessionId],
  )
  const runMonitors = useMemo(() => monitors.filter((m) => m.kind === "run"), [monitors])
  // Fired-once guard so a settled run invalidates exactly once, and a run seen
  // live so its later absence reads as "finished" rather than "not yet listed".
  const handledRunRef = useRef<Set<string>>(new Set())
  const seenActiveRef = useRef<Set<string>>(new Set())
  const runRefCountRef = useRef(0)
  const changeCardCountRef = useRef(0)
  const [awaitingResume, setAwaitingResume] = useState(false)
  const [input, setInput] = useState("")
  // slashHighlight is the keyboard-nav position, slashDismissed records an
  // Escape for the text currently typed. handleInputChange clears the
  // dismissal on further typing, so a fresh `/` always reopens the menu.
  const [slashHighlight, setSlashHighlight] = useState(0)
  const [slashDismissed, setSlashDismissed] = useState(false)
  const slashItems = slashDismissed ? [] : (matchSlashCommands(input) ?? [])
  const slashOpen = slashItems.length > 0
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
  // Also invalidates sessions, since the model's activate-skill tool may
  // have flipped active_skill mid-turn and the slash control reads it off
  // this same list.
  useEffect(() => {
    if (!liveMessageId) return
    if (turn.status !== "done" && turn.status !== "error" && turn.status !== "cancelled") return
    finishedRef.current.add(liveMessageId)
    if (turn.error) liveErrorsRef.current.set(liveMessageId, turn.error)
    qc.invalidateQueries({ queryKey: keys.agentSessions() })
    if (projectId) qc.invalidateQueries({ queryKey: keys.projectContents(projectId) })
    refetch().then(() => setLiveMessageId((cur) => (cur === liveMessageId ? null : cur)))
  }, [turn.status, turn.error, refetch, liveMessageId, qc, projectId])

  // Live pickup: once a monitored run settles (terminal in the active list, or
  // gone after being seen there), refresh messages so the resume effect above
  // arms the new streaming turn, and sessions so the waiting line clears. Walks
  // every run monitor, each guarded independently so it is only counted once,
  // but several settling in the same pass still fire one shared refresh.
  useEffect(() => {
    if (activeRuns == null) return
    let anySettled = false
    for (const monitor of runMonitors) {
      const id = monitor.subject_id
      if (handledRunRef.current.has(id)) continue
      const row = activeRuns.find((r) => r.id === id)
      if (row && !isTerminalRun(row.status)) {
        seenActiveRef.current.add(id)
        continue
      }
      const terminal = row != null && isTerminalRun(row.status)
      const gone = row == null && seenActiveRef.current.has(id)
      if (!terminal && !gone) continue
      handledRunRef.current.add(id)
      anySettled = true
    }
    if (!anySettled) return
    qc.invalidateQueries({ queryKey: ["agent-messages", sessionId] })
    qc.invalidateQueries({ queryKey: keys.agentSessions() })
    setAwaitingResume(true)
  }, [runMonitors, activeRuns, qc, sessionId])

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
      qc.invalidateQueries({ queryKey: keys.agentSessions() })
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

  /** Sends one message and arms the stream of the turn it starts. */
  const startTurn = (content: string, onSent?: () => void) => {
    send.mutate(content, {
      onSuccess: (result) => {
        onSent?.()
        setLiveMessageId(result.message_id)
      },
    })
  }

  // Only a send that lands clears the composer, so a rejected one keeps the text.
  const submit = (content: string) => startTurn(content, () => setInput(""))

  // The ref guards a resend on re-render, the parent's clear one after a remount.
  const initialSentRef = useRef(false)
  useEffect(() => {
    if (!initialMessage || initialSentRef.current) return
    initialSentRef.current = true
    startTurn(initialMessage)
    onInitialSent?.()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fire once for the handed-in message; the ref guards a resend
  }, [initialMessage])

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

  const handleInputChange = (v: string) => {
    setInput(v)
    setSlashDismissed(false)
    setSlashHighlight(0)
  }

  // A skill already active is not offered, so this never re-triggers it.
  // Only a successful activation clears the composer, matching `submit`'s
  // convention: a failed one (422/network) keeps the typed text.
  const handleSlashSelect = (command: string) => {
    if (command === activeSkill) return
    setSlashDismissed(false)
    setSlashHighlight(0)
    activateSkill.mutate(command, { onSuccess: () => setInput("") })
  }

  // No-op when the menu is closed, so normal Enter-to-submit passes through.
  // Otherwise Enter picks the highlighted entry instead of submitting the
  // literal text, and arrows move the highlight without leaving the textarea.
  const handleComposerKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (!slashOpen) return
    if (event.key === "ArrowDown") {
      event.preventDefault()
      setSlashHighlight((i) => (i + 1) % slashItems.length)
    } else if (event.key === "ArrowUp") {
      event.preventDefault()
      setSlashHighlight((i) => (i - 1 + slashItems.length) % slashItems.length)
    } else if (event.key === "Enter") {
      event.preventDefault()
      const item = slashItems[slashHighlight]
      if (item) handleSlashSelect(item.command)
    } else if (event.key === "Escape") {
      event.preventDefault()
      setSlashDismissed(true)
    }
  }

  const composer = (
    <PromptInput
      className="mx-auto w-full max-w-3xl"
      value={input}
      onChange={handleInputChange}
      onKeyDown={handleComposerKeyDown}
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
      modelSlot={
        <ModelPicker
          value={sessionModel}
          onChange={(m) => updateSession.mutate({ model: m === agentModels[0] ? null : m })}
        />
      }
      menuSlot={
        slashOpen ? (
          <SlashMenu
            items={slashItems}
            activeSkill={activeSkill}
            highlightedIndex={slashHighlight}
            onHighlight={setSlashHighlight}
            onSelect={handleSlashSelect}
          />
        ) : undefined
      }
    />
  )

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <Conversation>
        <ConversationContent className="mx-auto w-full max-w-3xl gap-4 px-6 py-6">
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
        {monitors.length > 0 && !streaming && (
          <div className="mx-auto flex w-full max-w-3xl flex-wrap items-center gap-2 pb-2 text-xs text-muted-foreground">
            <Loader2 className="size-3.5 shrink-0 animate-spin" />
            <span>Waiting on {monitorSummary(monitors)}, will resume automatically</span>
            {runMonitors.map((m) => (
              <RunChip key={m.id} runId={m.subject_id} name={m.name} />
            ))}
          </div>
        )}
        {composer}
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

/** "1 run and 1 task", "2 runs", "1 task" — a count per monitor kind, in that
 * order, joined for the waiting line. */
function monitorSummary(monitors: MonitorResponse[]): string {
  const runs = monitors.filter((m) => m.kind === "run").length
  const tasks = monitors.filter((m) => m.kind === "task").length
  const parts: string[] = []
  if (runs > 0) parts.push(`${runs} run${runs === 1 ? "" : "s"}`)
  if (tasks > 0) parts.push(`${tasks} task${tasks === 1 ? "" : "s"}`)
  return parts.join(" and ")
}
