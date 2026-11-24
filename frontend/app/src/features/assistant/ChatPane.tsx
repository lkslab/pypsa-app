import { useRef, useState } from "react"
import { Conversation, ConversationContent } from "./Conversation"
import { PromptInput } from "./PromptInput"
import { ChatMessage } from "./ChatMessage"
import { ModelPicker } from "./ModelPicker"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { MonitorCard } from "./MonitorCard"
import { StudyReviewCard } from "./StudyReviewCard"
import { isSettingsRefusal, liveReply, turnViewOf } from "./turn"
import type { AgentMessageResponse, AgentSessionView, SkillName } from "@/lib/api/types"
import {
  useCancelAgentSession,
  useRegenerateMessage,
  useSendAgentMessage,
  useSessionStudy,
  useSetActiveVersion,
  useUpdateAgentSession,
  type OutgoingMessage,
} from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { viewContext } from "@/workspace"
import { ChatProjectContext } from "./chat-project"
import { clearChatDraft, peekChatDraft, sessionDraftKey, stashChatDraft } from "./drafts"

/**
 * One conversation over the caller's `useSessionView` data, plus the composer.
 */
export function ChatPane({
  sessionId,
  projectId,
  view,
  fill,
}: {
  sessionId: string
  projectId: string
  view: AgentSessionView | undefined
  fill?: boolean
}) {
  const send = useSendAgentMessage(sessionId)
  const regenerate = useRegenerateMessage(sessionId)
  const setVersion = useSetActiveVersion(sessionId)
  const cancel = useCancelAgentSession(sessionId)
  const updateSession = useUpdateAgentSession(sessionId)
  const study = useSessionStudy(sessionId, view?.skills?.includes("study") ?? false)
  const { agentModels, agent, mode } = useAuth()
  // Until the version loads, `agent` is only a default, so the composer stays usable.
  const noWorkingModel = mode !== "loading" && agent === "unconfigured"
  // Selecting the default stores null, so the session follows a later change of
  // the instance default.
  const sessionModel = view?.model ?? agentModels[0]
  const messages = view?.messages ?? []
  const last = messages.length - 1
  const live = liveReply(messages)
  const draftKey = sessionDraftKey(sessionId)
  const [input, setInput] = useState(() => peekChatDraft(draftKey) ?? "")
  const [skill, setSkill] = useState<SkillName | null>(null)
  const changeInput = (text: string) => {
    setInput(text)
    stashChatDraft(draftKey, text)
  }

  /** Sends one message; the stream announces the turn it starts. `useMutation`
   * hands back a fresh result object every render, so wrapping this in
   * `useCallback` would buy no stable identity anyway. */
  const startTurn = (message: OutgoingMessage, onSent?: () => void, onFailed?: () => void) => {
    // mutateAsync, not mutate: per-call callbacks are dropped once the pane unmounts.
    send.mutateAsync(message).then(
      () => onSent?.(),
      () => onFailed?.(),
    )
  }

  // The stash is cleared at send start so a pane that unmounts mid-flight leaves
  // none behind; only a rejected send puts it back, and the input is cleared only
  // when one lands.
  // The armed skill likewise stays armed until a send lands.
  const submit = (message: Omit<OutgoingMessage, "context">) => {
    clearChatDraft(draftKey)
    startTurn(
      { ...message, context: viewContext(projectId) },
      () => {
        setInput("")
        setSkill(null)
      },
      () => {
        if (peekChatDraft(draftKey) === undefined) stashChatDraft(draftKey, input)
      },
    )
  }

  // Retry and Regenerate share one callback, cached by id so the memoized ChatMessage
  // keeps its identity, which is also why the in-flight guard reads a ref.
  const busy = send.isPending || regenerate.isPending || setVersion.isPending
  const regenerateRef = useRef(regenerate)
  regenerateRef.current = regenerate
  const regenerateCacheRef = useRef<Map<string, () => void>>(new Map())
  const getRegenerate = (
    message: AgentMessageResponse,
    index: number,
  ): (() => void) | undefined => {
    if (busy || live) return undefined
    const eligible =
      index === last &&
      message.role === "assistant" &&
      (message.status === "complete" ||
        message.status === "error" ||
        message.status === "interrupted" ||
        message.status === "cancelled") &&
      !isSettingsRefusal(message.failure)
    if (!eligible) return undefined
    const cached = regenerateCacheRef.current.get(message.id)
    if (cached) return cached
    const callback = () => {
      const { isPending, mutate } = regenerateRef.current
      if (!isPending) mutate(message.id)
    }
    regenerateCacheRef.current.set(message.id, callback)
    return callback
  }

  // Version arrows sit on the same last reply and stay mounted, disabled through
  // `versionPending`, while a request is in flight. `index` is the 1-based target.
  const setVersionRef = useRef(setVersion)
  setVersionRef.current = setVersion
  const setVersionCacheRef = useRef<Map<string, (index: number) => void>>(new Map())
  const getSetVersion = (
    message: AgentMessageResponse,
    index: number,
  ): ((index: number) => void) | undefined => {
    if (live || index !== last || message.version_count == null) return undefined
    const cached = setVersionCacheRef.current.get(message.id)
    if (cached) return cached
    const callback = (target: number) =>
      setVersionRef.current.mutate({ messageId: message.id, index: target })
    setVersionCacheRef.current.set(message.id, callback)
    return callback
  }

  const composer = (
    <PromptInput
      className="mx-auto w-full max-w-3xl"
      value={input}
      onChange={changeInput}
      onSubmit={submit}
      skill={skill}
      onSkillChange={setSkill}
      loadedSkills={view?.skills}
      status={live ? "streaming" : "ready"}
      onStop={() => cancel.mutate()}
      disabled={send.isPending || regenerate.isPending || noWorkingModel}
      placeholder={noWorkingModel ? "No working model yet" : "Ask about your networks…"}
      autoFocus={fill}
      modelSlot={
        <ModelPicker
          value={sessionModel}
          onChange={(m) => updateSession.mutate({ model: m === agentModels[0] ? null : m })}
        />
      }
    />
  )

  return (
    <ChatProjectContext.Provider value={projectId}>
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <Conversation>
          <ConversationContent className="mx-auto w-full max-w-3xl gap-4 px-6 py-6">
            {messages.map((m, i) => (
              <ChatMessage
                key={m.id}
                view={turnViewOf(m, sessionId)}
                onRegenerate={getRegenerate(m, i)}
                onSetVersion={getSetVersion(m, i)}
                versionPending={i === last && busy}
                isLast={i === last}
              />
            ))}
          </ConversationContent>
        </Conversation>
        <div className="px-6 pb-4">
          <StudyReviewCard study={study.data?.study} />
          <MonitorCard monitors={view?.monitors ?? []} sessionId={sessionId} />
          {composer}
          {noWorkingModel && (
            <p className="mx-auto mt-2 w-full max-w-3xl text-xs text-muted-foreground">
              <ModelSettingsHint link="Manage models" ask="Ask an admin to enable a model" />
            </p>
          )}
        </div>
      </div>
    </ChatProjectContext.Provider>
  )
}
