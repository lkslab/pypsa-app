import { useEffect, useRef, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { PromptInput } from "./PromptInput"
import {
  createAgentSession,
  sendAgentMessage,
  showApiError,
  useAgentTopics,
  useCreateProject,
  type OutgoingMessage,
} from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import {
  clearChatDraft,
  newChatDraftKey,
  peekChatDraft,
  sessionDraftKey,
  stashChatDraft,
} from "./drafts"
import { viewContext } from "@/workspace"
import { ModelPicker } from "./ModelPicker"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { useActiveSessions, useRequestedMessage } from "./sessions"
import { TopicTiles } from "./TopicTiles"

/**
 * The no-session hero, a centered heading, the composer, study topic tiles and the
 * model picker. There is no session yet, so the first send creates one with
 * the model chosen here, posts the message to it, makes it the project's
 * active session, then calls `onStarted`. A failed post is toasted and the
 * text is left as the new session's draft for the pane to offer again.
 * A picked topic may be sent with no text.
 * Without a `projectId` (the zero-projects landing), the first send creates
 * the project too, before the session. `onStarted`'s argument names whichever
 * project the session landed in, so a caller that never passed one still
 * learns it. `onSendingChange`, when given, mirrors the composer's own
 * in-flight state up to the caller — the zero-projects landing latches on it
 * to hold the composer mounted through a send that outlives the project list
 * flipping away from empty.
 */
export function NewChatComposer({
  projectId,
  onStarted,
  onSendingChange,
}: {
  projectId?: string
  onStarted?: (projectId: string) => void
  onSendingChange?: (sending: boolean) => void
}) {
  const { agentModels, agent, mode } = useAuth()
  // Until the version loads, `agent` is only a default, so the composer stays usable.
  const noWorkingModel = mode !== "loading" && agent === "unconfigured"
  // The zero-projects landing has no project to key a draft under, so it keeps none.
  const draftKey = projectId ? newChatDraftKey(projectId) : undefined
  const [input, setInput] = useState(() => (draftKey && peekChatDraft(draftKey)) || "")
  const changeInput = (text: string) => {
    setInput(text)
    if (draftKey) stashChatDraft(draftKey, text)
  }
  const [pendingModel, setPendingModel] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  useEffect(() => {
    onSendingChange?.(sending)
  }, [sending, onSendingChange])
  const [picked, setPicked] = useState<string | null>(null)
  const { data: topics = [] } = useAgentTopics(projectId)
  const root = useRef<HTMLDivElement>(null)
  const pick = (id: string | null) => {
    setPicked(id)
    root.current?.querySelector("textarea")?.focus()
  }
  const createProject = useCreateProject()
  // A retry after a failed session create must not make a second project.
  // Once the first send's own create succeeds, its id is kept here and
  // reused rather than asking createProject again.
  const createdProjectId = useRef<string | null>(null)

  const qc = useQueryClient()
  const setActiveSession = useActiveSessions((s) => s.setActiveSession)

  /** Creates the session, sends, and opens it; a rejected post is toasted and left
   * as the new session's draft. True once the session exists. */
  const start = async (
    message: Omit<OutgoingMessage, "context">,
    model: string | null,
    topic: string | null,
  ): Promise<boolean> => {
    setSending(true)
    let resolvedProjectId = projectId ?? createdProjectId.current ?? undefined
    try {
      if (!resolvedProjectId) {
        resolvedProjectId = (await createProject.mutateAsync({})).id
        createdProjectId.current = resolvedProjectId
      }
      const session = await createAgentSession(qc, resolvedProjectId, model, topic)
      try {
        await sendAgentMessage(session.id, {
          ...message,
          context: viewContext(resolvedProjectId),
        })
      } catch (error) {
        showApiError(error)
        stashChatDraft(sessionDraftKey(session.id), message.content)
      }
      setActiveSession(resolvedProjectId, session.id)
      onStarted?.(resolvedProjectId)
      return true
    } catch (error) {
      // A failed project create is already reported by that mutation's own
      // onError. resolvedProjectId only lands once that step has succeeded (or
      // a prior attempt's project is being reused), so its presence here means
      // the session create is what failed.
      if (resolvedProjectId) showApiError(error)
      setSending(false)
      return false
    }
  }

  const submit = async (message: Omit<OutgoingMessage, "context">) => {
    const model = pendingModel && pendingModel !== agentModels[0] ? pendingModel : null
    if (!(await start(message, model, picked))) return
    setInput("")
    setPicked(null)
    if (draftKey) clearChatDraft(draftKey)
  }

  // A requested message (`requestChatMessage`) goes out with the default model
  // and no topic, leaving the typed input, pick and draft alone. The landing has
  // no project to key a request under, so it never takes one.
  useRequestedMessage(
    projectId ?? "",
    Boolean(projectId) && !sending && !noWorkingModel,
    (text) => void start({ content: text }, null, null),
  )

  return (
    <div ref={root} className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col items-stretch justify-center gap-6 px-6 py-10">
        <h2 className="text-center text-2xl font-semibold">Where would you like to start?</h2>
        <PromptInput
          className="mx-auto w-full max-w-3xl"
          value={input}
          onChange={changeInput}
          onSubmit={submit}
          status="ready"
          onStop={() => {}}
          disabled={sending || noWorkingModel}
          placeholder={noWorkingModel ? "No working model yet" : "Ask about your networks…"}
          autoFocus
          allowEmpty={picked !== null}
          modelSlot={
            <ModelPicker value={pendingModel ?? agentModels[0]} onChange={setPendingModel} />
          }
        />
        {noWorkingModel && (
          <p className="text-center text-xs text-muted-foreground">
            <ModelSettingsHint link="Manage models" ask="Ask an admin to enable a model" />
          </p>
        )}
        <TopicTiles topics={topics} picked={picked} onPick={pick} />
      </div>
    </div>
  )
}
