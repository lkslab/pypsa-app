import { useQueryClient } from "@tanstack/react-query"
import { useEffect, useMemo, useRef, useState } from "react"
import { Conversation, ConversationContent } from "./ai-elements/conversation"
import { PromptInput } from "./ai-elements/prompt-input"
import { ChatMessage } from "./ChatMessage"
import { questionOf } from "./question"
import type { QuestionCardActions } from "./QuestionCard"
import { ModelPicker } from "./ModelPicker"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { MonitorCard } from "./MonitorCard"
import { liveStatus, useCachedTurnViews, type TurnFailure } from "./turn"
import { useAgentTurn } from "@/lib/api/agent-stream"
import type { AgentMessageResponse, AnswerPart } from "@/lib/api/client"
import {
  keys,
  useAgentMessages,
  useAgentSession,
  useCancelAgentSession,
  useRegenerateMessage,
  useSendAgentMessage,
  useSetActiveVersion,
  useUpdateAgentSession,
  type OutgoingMessage,
} from "@/lib/api/queries"
import type { ToolEffectContext } from "@/lib/api/tool-effects"
import { useAuth } from "@/stores/auth"
import { clearChatDraft, peekChatDraft, sessionDraftKey, stashChatDraft } from "@/stores/chat-drafts"
import { openTab } from "@/stores/tabs"

/**
 * One conversation. The turns so far, the turn in flight, and the composer.
 * A project id scopes the caches a streamed tool result's `touched` resources refresh, while this pane's own session and
 * message queries key off `sessionId` alone. An `initialMessage` is the first
 * message of a just-created session, sent once on mount then cleared by the
 * parent through `onInitialSent`. A `queuedMessage` is one handed in from
 * outside the chat (a Results board's Adjust prompt) into a session that
 * already runs: sent as a turn the moment it arrives, reported through
 * `onQueuedSent`, and unlike the initial message it opens no tab.
 */
export function ChatPane({
  sessionId,
  projectId,
  fill,
  initialMessage,
  onInitialSent,
  queuedMessage,
  onQueuedSent,
}: {
  sessionId: string
  projectId?: string
  fill?: boolean
  initialMessage?: OutgoingMessage
  onInitialSent?: () => void
  queuedMessage?: OutgoingMessage
  onQueuedSent?: () => void
}) {
  const qc = useQueryClient()
  const { data: messages, refetch } = useAgentMessages(sessionId)
  const { data: agentSession } = useAgentSession(sessionId)
  const send = useSendAgentMessage(sessionId)
  const regenerate = useRegenerateMessage(sessionId)
  const setVersion = useSetActiveVersion(sessionId)
  const cancel = useCancelAgentSession(sessionId)
  const updateSession = useUpdateAgentSession(sessionId)
  const { agentModels, agent, mode } = useAuth()
  // Until the version loads, `agent` is only a default, so the composer stays usable.
  const noWorkingModel = mode !== "loading" && agent === "unconfigured"
  // Selecting the default stores null, so the session follows a later change of
  // the instance default.
  const sessionModel = agentSession?.model ?? agentModels[0]
  // Memoized so the drop-detection effect below only reruns on an actual new
  // monitors array from the query, not the `?? []` fallback's fresh identity
  // on every render while agentSession is still undefined.
  const monitors = useMemo(() => agentSession?.monitors ?? [], [agentSession?.monitors])
  const [liveMessageId, setLiveMessageId] = useState<string | null>(null)
  const toolEffectCtx: ToolEffectContext = useMemo(() => ({ sessionId, projectId }), [sessionId, projectId])
  const turn = useAgentTurn(sessionId, liveMessageId, toolEffectCtx)
  const draftKey = sessionDraftKey(sessionId)
  const [input, setInput] = useState(() => peekChatDraft(draftKey) ?? "")
  const changeInput = (text: string) => {
    setInput(text)
    stashChatDraft(draftKey, text)
  }
  // Bumped when a card hands the composer a lead-in, so the caret lands after it.
  const [focusSignal, setFocusSignal] = useState(0)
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
  // detail names no live turn, fall back to the open (queued or streaming)
  // assistant row in the messages cache.
  // A stale streaming row for a finished turn self-corrects, the events route
  // replays the settled log and ends in `done`, and the handover refetches.
  useEffect(() => {
    if (liveMessageId) return
    const candidate =
      agentSession?.live_message_id ??
      messages?.findLast((m) => m.role === "assistant" && (m.status === "streaming" || m.status === "queued"))?.id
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
      qc.invalidateQueries({ queryKey: keys.figureDecisions(sessionId) })
    }
  }, [monitors, agentSession?.live_message_id, liveMessageId, qc, sessionId])

  // Hand a finished turn over to its persisted message. The id guards on entry and
  // on clear stop a second refetch and keep a send that lands mid-refetch armed.
  // Only the messages list and this session's detail refresh here, a tool result's `touched` resources refresh live in useAgentTurn through `effectKeys`.
  useEffect(() => {
    if (!liveMessageId) return
    if (turn.status === "idle" || turn.status === "streaming") return
    finishedRef.current.add(liveMessageId)
    if (turn.error) liveErrorsRef.current.set(liveMessageId, { error: turn.error, configError: turn.configError })
    handoverPendingRef.current = true
    qc.invalidateQueries({ queryKey: keys.agentSession(sessionId) })
    qc.invalidateQueries({ queryKey: keys.figureDecisions(sessionId) })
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
  // Each question card's answer, from the user message that followed it: the
  // card compacts to it, keyed by the card's id (the tool call's).
  const answers = useMemo(() => {
    const byQuestion = new Map<string, AnswerPart>()
    for (const m of messages ?? []) {
      if (m.role !== "user") continue
      for (const part of m.parts.parts ?? []) if (part.type === "answer") byQuestion.set(part.question_id, part)
    }
    return byQuestion
  }, [messages])
  const answerFor = (m: AgentMessageResponse): AnswerPart | undefined => {
    const question = m.role === "assistant" ? questionOf(m.parts.parts ?? []) : undefined
    return question ? answers.get(question.id) : undefined
  }
  // The card still waiting for an answer: on the last reply, its turn
  // complete, nothing in flight. A typed message then answers it too.
  const lastPersisted = persisted.at(-1)
  const liveQuestion =
    !liveMessageId && lastPersisted?.role === "assistant" && lastPersisted.status === "complete"
      ? questionOf(lastPersisted.parts.parts ?? [])
      : undefined
  const openQuestion = liveQuestion && !answers.has(liveQuestion.id) ? liveQuestion : undefined
  // Keeps each persisted message's TurnView identity stable across the ~100ms
  // stream flush ticks, so the memoized ChatMessage below only re-renders the
  // live turn.
  const views = useCachedTurnViews(persisted, sessionId, (m) => liveErrorsRef.current.get(m.id))

  /** Sends one message and arms the stream of the turn it starts. `useMutation`
   * hands back a fresh result object every render, so wrapping this in
   * `useCallback` would buy no stable identity anyway. */
  const startTurn = (message: OutgoingMessage, onSent?: () => void, onFailed?: () => void) => {
    // mutateAsync, not mutate: per-call callbacks are dropped once the pane unmounts.
    send.mutateAsync(message).then(
      (result) => {
        onSent?.()
        setLiveMessageId(result.message_id)
      },
      () => onFailed?.(),
    )
  }

  // The stash is cleared at send start so a pane that unmounts mid-flight leaves
  // none behind; only a rejected send puts it back, and the input is cleared only
  // when one lands. Typed while a card waits, the text answers that card.
  const submit = (message: OutgoingMessage) => {
    clearChatDraft(draftKey)
    const outgoing: OutgoingMessage =
      openQuestion && !message.answer ? { ...message, answer: { question_id: openQuestion.id, values: [] } } : message
    startTurn(
      outgoing,
      () => setInput(""),
      () => {
        if (peekChatDraft(draftKey) === undefined) stashChatDraft(draftKey, input)
      },
    )
  }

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

  // A queued message fires once per object handed in. `startTurn` is remade
  // every render, so it is read through a ref rather than listed as a dep.
  const startTurnRef = useRef(startTurn)
  startTurnRef.current = startTurn
  const onQueuedSentRef = useRef(onQueuedSent)
  onQueuedSentRef.current = onQueuedSent
  const queuedRef = useRef<OutgoingMessage | null>(null)
  useEffect(() => {
    if (!queuedMessage || queuedRef.current === queuedMessage) return
    queuedRef.current = queuedMessage
    startTurnRef.current(queuedMessage)
    onQueuedSentRef.current?.()
  }, [queuedMessage])

  // Retry and Regenerate share one callback, cached by id so the memoized ChatMessage
  // keeps its identity, which is also why the in-flight guard reads a ref.
  const busy = send.isPending || regenerate.isPending || setVersion.isPending
  const regenerateRef = useRef(regenerate)
  regenerateRef.current = regenerate
  const regenerateCacheRef = useRef<Map<string, () => void>>(new Map())
  const getRegenerate = (message: AgentMessageResponse, index: number): (() => void) | undefined => {
    if (busy) return undefined
    const eligible =
      !liveMessageId &&
      index === persisted.length - 1 &&
      message.role === "assistant" &&
      (message.status === "complete" ||
        message.status === "error" ||
        ((message.status === "streaming" || message.status === "queued") && liveErrorsRef.current.has(message.id)) ||
        message.status === "interrupted" ||
        message.status === "cancelled")
    if (!eligible) return undefined
    if (liveErrorsRef.current.get(message.id)?.configError) return undefined
    const cached = regenerateCacheRef.current.get(message.id)
    if (cached) return cached
    const callback = () => {
      const { isPending, mutate } = regenerateRef.current
      if (isPending) return
      mutate(message.id, {
        onSuccess: (result) => {
          // Drop the replaced reply now, so it does not render beside the new
          // stream until the invalidation's refetch lands.
          qc.setQueryData<AgentMessageResponse[]>(keys.agentMessages(sessionId), (old) =>
            old?.filter((m) => m.id !== message.id),
          )
          setLiveMessageId(result.message_id)
        },
      })
    }
    regenerateCacheRef.current.set(message.id, callback)
    return callback
  }

  // The open card's actions, one object per card id so the memoized ChatMessage
  // keeps its identity while the card waits. Choosing posts the values as an
  // answer-only message; the objection path hands the composer a lead-in.
  const questionActionsRef = useRef<{ id: string; actions: QuestionCardActions } | null>(null)
  const getQuestionActions = (message: AgentMessageResponse): QuestionCardActions | undefined => {
    if (busy || !openQuestion || message.id !== lastPersisted?.id) return undefined
    if (questionActionsRef.current?.id !== openQuestion.id) {
      const questionId = openQuestion.id
      questionActionsRef.current = {
        id: questionId,
        actions: {
          onAnswer: (values) => startTurnRef.current({ content: "", answer: { question_id: questionId, values } }),
          onTypeInstead: (leadIn) => {
            setInput(leadIn)
            stashChatDraft(draftKey, leadIn)
            setFocusSignal((n) => n + 1)
          },
        },
      }
    }
    return questionActionsRef.current.actions
  }

  // Version arrows sit on the same last reply and stay mounted, disabled through
  // `versionPending`, while a request is in flight. `index` is the 1-based target.
  const setVersionRef = useRef(setVersion)
  setVersionRef.current = setVersion
  const setVersionCacheRef = useRef<Map<string, (index: number) => void>>(new Map())
  const getSetVersion = (message: AgentMessageResponse, index: number): ((index: number) => void) | undefined => {
    if (liveMessageId || index !== persisted.length - 1 || message.version_count == null) return undefined
    const cached = setVersionCacheRef.current.get(message.id)
    if (cached) return cached
    const callback = (target: number) => setVersionRef.current.mutate({ messageId: message.id, index: target })
    setVersionCacheRef.current.set(message.id, callback)
    return callback
  }

  const composer = (
    <PromptInput
      className="mx-auto w-full max-w-3xl"
      value={input}
      onChange={changeInput}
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
      disabled={send.isPending || regenerate.isPending || noWorkingModel}
      placeholder={
        noWorkingModel
          ? "No working model yet"
          : openQuestion
            ? "Your answer, in your own words…"
            : "Ask about your networks…"
      }
      autoFocus={fill}
      focusSignal={focusSignal}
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
        <Conversation>
          <ConversationContent className="mx-auto w-full max-w-3xl gap-4 px-6 py-6">
            {/* One keyed list, so the live turn keeps its state (the logo's landing)
                when it hands over to its persisted row. */}
            {[
              ...persisted.map((m, i) => (
                <ChatMessage
                  key={m.id}
                  view={views[i]}
                  onRegenerate={getRegenerate(m, i)}
                  onSetVersion={getSetVersion(m, i)}
                  versionPending={i === persisted.length - 1 && busy}
                  isLast={!liveMessageId && i === persisted.length - 1}
                  answer={answerFor(m)}
                  questionActions={getQuestionActions(m)}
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
