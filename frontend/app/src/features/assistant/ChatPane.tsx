import { useQueryClient } from "@tanstack/react-query"
import { useEffect, useMemo, useRef, useState } from "react"
import { Conversation, ConversationContent } from "./ai-elements/conversation"
import { PromptInput } from "./ai-elements/prompt-input"
import { ChatMessage } from "./ChatMessage"
import { ModelPicker } from "./ModelPicker"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { MonitorCard } from "./MonitorCard"
import { PLAYGROUND } from "./study-types"
import { StudyTypeChip } from "./StudyTypeChip"
import { liveStatus, partsText, useCachedTurnViews, type TurnFailure } from "./turn"
import { useAgentTurn } from "@/lib/api/agent-stream"
import type { AgentMessageResponse } from "@/lib/api/client"
import {
  keys,
  useAgentMessages,
  useAgentSession,
  useCancelAgentSession,
  useSendAgentMessage,
  useUpdateAgentSession,
} from "@/lib/api/queries"
import type { ToolEffectContext } from "@/lib/api/tool-effects"
import { PlotDataProvider } from "@/features/reports"
import { useAuth } from "@/stores/auth"
import { openTab } from "@/stores/tabs"

/**
 * One conversation. The turns so far, the turn in flight, and the composer.
 * A project id scopes the tool-effects table (workdir, workflow status,
 * figures) a streamed tool call refreshes; this pane's own session and
 * message queries key off `sessionId` alone. An `initialMessage` is the first
 * message of a just-created session, sent once on mount then cleared by the
 * parent through `onInitialSent`.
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
  const { data: agentSession } = useAgentSession(sessionId)
  const send = useSendAgentMessage(sessionId)
  const cancel = useCancelAgentSession(sessionId)
  const updateSession = useUpdateAgentSession(sessionId)
  const { agentModels, agent } = useAuth()
  const noWorkingModel = agent === "unconfigured"
  // Selecting the default stores null, so the session follows a later change of
  // the instance default.
  const sessionModel = agentSession?.model ?? agentModels[0]
  const studyType = agentSession?.study_type ?? null
  const boundReportId = agentSession?.report_id
  // Memoized so the drop-detection effect below only reruns on an actual new
  // monitors array from the query, not the `?? []` fallback's fresh identity
  // on every render while agentSession is still undefined.
  const monitors = useMemo(() => agentSession?.monitors ?? [], [agentSession?.monitors])
  const [liveMessageId, setLiveMessageId] = useState<string | null>(null)
  const toolEffectCtx: ToolEffectContext = useMemo(
    () => ({ sessionId, projectId, boundReportId }),
    [sessionId, projectId, boundReportId],
  )
  const turn = useAgentTurn(sessionId, liveMessageId, toolEffectCtx)
  const [input, setInput] = useState("")
  // Ids the client has already seen through to a terminal state. The session
  // detail poll can still answer with a stale live_message_id for one this
  // client already ran to done/error/cancelled (a beat before the server
  // commits its own clear), so without this the sync effect below would
  // re-arm the same id forever, opening a fresh EventSource on every render.
  const finishedRef = useRef<Set<string>>(new Set())
  // The server stores that a turn failed but not why, so the handover to the
  // refetched message would drop back to the generic line. Keep the stream's own
  // wording by message id for as long as the page lives.
  const liveErrorsRef = useRef<Map<string, TurnFailure>>(new Map())
  // True from the moment the turn-end handover below starts invalidating
  // through to its own clear of liveMessageId. A poll response carrying a
  // monitor drop can land in that window - its own invalidation would only
  // duplicate the handover's, so the drop-detection effect skips firing
  // while this is set.
  const handoverPendingRef = useRef(false)

  // Attach to the session's live turn: a reload finds one already streaming,
  // and a monitor's resume turn arrives the same way once the session poll
  // (armed inside useAgentSession while a monitor is pending) picks it up.
  // This is the only turn-discovery path besides the immediate
  // TurnStartedResponse.message_id startTurn arms below. When the session
  // detail names no live turn, fall back to the streaming assistant row in the
  // messages cache. A remount (workspace layout flip, chat toggle) drops the
  // local live id while the cached session detail, fetched before the turn
  // started, is still fresh and says null. A stale streaming row for an
  // already-finished turn self-corrects - the events route answers with a bare
  // `done` and the handover refetches.
  useEffect(() => {
    if (liveMessageId) return
    const candidate =
      agentSession?.live_message_id ??
      messages?.findLast((m) => m.role === "assistant" && m.status === "streaming")?.id
    if (candidate && !finishedRef.current.has(candidate)) setLiveMessageId(candidate)
  }, [agentSession?.live_message_id, liveMessageId, messages])

  // Ids the previous poll's monitors carried, so a monitor that drops out
  // between two polls can be told apart from one that is merely still there.
  const prevMonitorIdsRef = useRef<Set<string> | null>(null)
  // A resume turn's whole life (its streaming message row and its finish) can
  // fit inside one poll gap: the monitor that was pending is simply gone next
  // poll, with no live_message_id ever appearing for this client to attach to.
  // Left alone, the reply would stay hidden until a reload or a window-focus
  // refetch. Catch it here instead: once a monitor id this client had seen
  // disappears without a live id showing up (from this poll or an already
  // attached turn), refetch the messages list once - the same one-shot
  // safety net the turn-end handover below uses, just triggered by absence
  // instead of by watching a stream to completion.
  useEffect(() => {
    const ids = new Set(monitors.map((m) => m.id))
    const prevIds = prevMonitorIdsRef.current
    prevMonitorIdsRef.current = ids
    if (!prevIds) return
    const dropped = [...prevIds].some((id) => !ids.has(id))
    if (dropped && !agentSession?.live_message_id && !liveMessageId && !handoverPendingRef.current) {
      qc.invalidateQueries({ queryKey: keys.agentMessages(sessionId) })
    }
  }, [monitors, agentSession?.live_message_id, liveMessageId, qc, sessionId])

  // Hand a finished turn over to its persisted message. The id guards on entry and
  // on clear stop a second refetch and keep a send that lands mid-refetch armed.
  // Only the messages list and this session's own detail refresh here - a tool
  // call's own effects (report writes, figure bundles, workdir changes, …) are
  // caught live through the tool-effects table inside useAgentTurn instead.
  useEffect(() => {
    if (!liveMessageId) return
    if (turn.status !== "done" && turn.status !== "error" && turn.status !== "cancelled") return
    finishedRef.current.add(liveMessageId)
    if (turn.error) liveErrorsRef.current.set(liveMessageId, { error: turn.error, configError: turn.configError })
    handoverPendingRef.current = true
    qc.invalidateQueries({ queryKey: keys.agentSession(sessionId) })
    // One call refreshes messages and sequences the clear - invalidateQueries
    // already refetches this active query, so a second explicit refetch()
    // right after would race it into issuing a duplicate request.
    qc
      .invalidateQueries({ queryKey: keys.agentMessages(sessionId) })
      .then(() => {
        handoverPendingRef.current = false
        setLiveMessageId((cur) => (cur === liveMessageId ? null : cur))
      })
  }, [turn.status, turn.error, turn.configError, liveMessageId, qc, sessionId])

  const persisted = (messages ?? []).filter((m) => m.id !== liveMessageId)
  const streaming = liveMessageId !== null && turn.status === "streaming"
  // Keeps each persisted message's TurnView identity stable across the ~100ms
  // stream flush ticks, so the memoized ChatMessage below only re-renders the
  // live turn.
  const views = useCachedTurnViews(persisted, sessionId, (m) => liveErrorsRef.current.get(m.id))

  /** Sends one message and arms the stream of the turn it starts. `useMutation`
   * hands back a fresh result object every render, so wrapping this in
   * `useCallback` would buy no stable identity anyway. */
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
    // The first message of a project session also opens its Context tab: the chat
    // has had the frame to itself so far, and from here on the tabs beside it are
    // where the work shows up.
    if (projectId) openTab({ kind: "context", sessionId })
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fire once for the handed-in message; the ref guards a resend
  }, [initialMessage])

  // Retry re-sends the message that produced the failed turn: an errored turn,
  // or an interrupted one only when a user message sits directly before it. A
  // resume turn is preceded by an event, not a user turn, and the resume
  // machinery re-drives it once the row leaves "streaming", so a manual retry
  // there would double up. Once a message becomes retryable its callback is
  // cached forever by id, so ChatMessage - memoized on prop identity - never
  // sees a fresh `onRetry` for a message that already had one.
  const retryCacheRef = useRef<Map<string, () => void>>(new Map())
  const getRetry = (message: AgentMessageResponse, index: number): (() => void) | undefined => {
    const retryable =
      message.status === "error" ||
      (message.status === "streaming" && liveErrorsRef.current.has(message.id)) ||
      (message.status === "interrupted" && persisted[index - 1]?.role === "user")
    if (!retryable) return undefined
    // The provider refused the model settings, so a resend would fail again.
    if (liveErrorsRef.current.get(message.id)?.configError) return undefined
    const cached = retryCacheRef.current.get(message.id)
    if (cached) return cached
    const prior = persisted
      .slice(0, index)
      .reverse()
      .find((m) => m.role === "user")
    const content = partsText(prior?.parts.parts ?? []).trim()
    // A failed turn with no user message before it cannot be re-sent. The error
    // line still shows, only the Retry button drops out.
    if (!content) return undefined
    const retry = () => startTurn(content)
    retryCacheRef.current.set(message.id, retry)
    return retry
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
      disabled={send.isPending || noWorkingModel}
      placeholder={
        noWorkingModel
          ? "No working model yet"
          : studyType === PLAYGROUND
            ? "Ask about a concept…"
            : "Ask about your networks…"
      }
      autoFocus={fill}
      chipSlot={
        studyType ? <StudyTypeChip id={studyType} /> : undefined
      }
      modelSlot={
        <ModelPicker
          value={sessionModel}
          onChange={(m) => updateSession.mutate({ model: m === agentModels[0] ? null : m })}
        />
      }
    />
  )

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <PlotDataProvider>
        <Conversation>
          <ConversationContent className="mx-auto w-full max-w-3xl gap-4 px-6 py-6">
            {/* One keyed list, so the live turn keeps its state (the logo's landing)
                when it hands over to its persisted row. */}
            {[
              ...persisted.map((m, i) => (
                <ChatMessage
                  key={m.id}
                  view={views[i]}
                  onRetry={getRetry(m, i)}
                  isLast={!liveMessageId && i === persisted.length - 1}
                />
              )),
              liveMessageId && (
                <ChatMessage
                  key={liveMessageId}
                  view={{
                    id: liveMessageId,
                    sessionId,
                    role: "assistant",
                    parts: turn.parts,
                    status: liveStatus(turn.status),
                    usage: turn.usage,
                    error: turn.error,
                    configError: turn.configError,
                  }}
                  isLast
                />
              ),
            ]}
          </ConversationContent>
        </Conversation>
      </PlotDataProvider>
      <div className="px-6 pb-4">
        <MonitorCard monitors={monitors} sessionId={sessionId} />
        {composer}
        {noWorkingModel && (
          <p className="mx-auto mt-2 w-full max-w-3xl text-xs text-muted-foreground">
            <ModelSettingsHint link="Manage models" ask="Ask an admin to enable a model" />
          </p>
        )}
      </div>
    </div>
  )
}
