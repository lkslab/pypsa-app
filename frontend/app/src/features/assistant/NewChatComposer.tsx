import { useEffect, useRef, useState } from "react"
import { PromptInput } from "./ai-elements/prompt-input"
import { createAgentSession, showApiError, useCreateProject, type OutgoingMessage } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { clearChatDraft, newChatDraftKey, peekChatDraft, stashChatDraft } from "@/stores/chat-drafts"
import { ModelPicker } from "./ModelPicker"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { studyType } from "./study-types"
import { StudyTypeTiles } from "./StudyTypeTiles"

/**
 * The no-session hero (Direction A): a centered heading, the composer with the
 * study-type panel tucked under it, and the model picker. There is no session
 * yet, so the first send creates one with the model chosen here, then hands
 * the message back to the parent, which swaps in the conversation. A tile is a
 * way of asking: picking one seeds its sentence into the composer (after any
 * text already there), the reader edits and sends, and the session learns
 * nothing of it.
 * Without a `projectId` (the zero-projects landing), the first send creates
 * the project too, before the session. `onStarted`'s third argument names
 * whichever project the session landed in, so a caller that never passed one
 * still learns it. `onSendingChange`, when given, mirrors the composer's own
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
  onStarted: (sessionId: string, firstMessage: OutgoingMessage, projectId: string) => void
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
  const [focusSignal, setFocusSignal] = useState(0)
  const [sending, setSending] = useState(false)
  const pickTile = (id: string) => {
    const seed = studyType(id)?.seed ?? ""
    changeInput(input.trim() ? `${input.trimEnd()}\n${seed}` : seed)
    setFocusSignal((n) => n + 1)
  }
  useEffect(() => {
    onSendingChange?.(sending)
  }, [sending, onSendingChange])
  const createProject = useCreateProject()
  // A retry after a failed session create must not make a second project.
  // Once the first send's own create succeeds, its id is kept here and
  // reused rather than asking createProject again.
  const createdProjectId = useRef<string | null>(null)

  const submit = async (message: OutgoingMessage) => {
    setSending(true)
    let resolvedProjectId = projectId ?? createdProjectId.current ?? undefined
    try {
      if (!resolvedProjectId) {
        resolvedProjectId = (await createProject.mutateAsync({})).id
        createdProjectId.current = resolvedProjectId
      }
      const model = pendingModel && pendingModel !== agentModels[0] ? pendingModel : null
      const session = await createAgentSession(resolvedProjectId, model)
      setInput("")
      if (draftKey) clearChatDraft(draftKey)
      onStarted(session.id, message, resolvedProjectId)
    } catch (error) {
      // A failed project create is already reported by that mutation's own
      // onError. resolvedProjectId only lands once that step has succeeded (or
      // a prior attempt's project is being reused), so its presence here means
      // the session create is what failed.
      if (resolvedProjectId) showApiError(error)
      setSending(false)
    }
  }

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col items-stretch justify-center gap-6 px-6">
        <h2 className="text-center text-2xl font-semibold">Where would you like to start?</h2>
        {/* The study-type panel tucks under the composer, so the two read as one stacked object. */}
        <div className="flex flex-col">
          <PromptInput
            className="mx-auto w-full max-w-3xl"
            elevated
            value={input}
            onChange={changeInput}
            onSubmit={submit}
            status="ready"
            onStop={() => {}}
            disabled={sending || noWorkingModel}
            placeholder={noWorkingModel ? "No working model yet" : "Ask about your networks…"}
            autoFocus
            focusSignal={focusSignal}
            modelSlot={
              <ModelPicker value={pendingModel ?? agentModels[0]} onChange={setPendingModel} />
            }
          />
          <StudyTypeTiles onPick={pickTile} />
        </div>
        {noWorkingModel && (
          <p className="text-center text-xs text-muted-foreground">
            <ModelSettingsHint link="Manage models" ask="Ask an admin to enable a model" />
          </p>
        )}
      </div>
    </div>
  )
}
