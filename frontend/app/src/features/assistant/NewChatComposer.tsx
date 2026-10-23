import { useEffect, useRef, useState } from "react"
import { PromptInput } from "./ai-elements/prompt-input"
import { createAgentSession, showApiError, useCreateProject, type OutgoingMessage } from "@/lib/api/queries"
import type { SkillName } from "@/lib/api/client"
import { useAuth } from "@/stores/auth"
import { clearChatDraft, newChatDraftKey, peekChatDraft, stashChatDraft } from "@/stores/chat-drafts"
import { ModelPicker } from "./ModelPicker"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { PLAYGROUND } from "./study-types"
import { StudyTypeChip } from "./StudyTypeChip"
import { StudyTypeTiles } from "./StudyTypeTiles"

/**
 * The no-session hero (Direction A): a centered heading, the composer, the
 * study-type tiles and the model picker. There is no session yet, so the first
 * send creates one with the model and the tile chosen here, then hands both
 * back to the parent, which swaps in the conversation. Picking a tile only
 * marks the composer with its chip, the reader still writes and sends.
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
  const [skill, setSkill] = useState<SkillName | null>(null)
  const [pendingModel, setPendingModel] = useState<string | null>(null)
  const [studyType, setStudyType] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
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
      const session = await createAgentSession(resolvedProjectId, model, studyType)
      setInput("")
      setSkill(null)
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
        <PromptInput
          className="mx-auto w-full max-w-3xl"
          value={input}
          onChange={changeInput}
          onSubmit={submit}
          skill={skill}
          onSkillChange={setSkill}
          status="ready"
          onStop={() => {}}
          disabled={sending || noWorkingModel}
          placeholder={
            noWorkingModel
              ? "No working model yet"
              : studyType === PLAYGROUND
                ? "Ask about a concept…"
                : "Ask about your networks…"
          }
          autoFocus
          chipSlot={
            studyType ? <StudyTypeChip id={studyType} onClear={() => setStudyType(null)} /> : undefined
          }
          modelSlot={
            <ModelPicker value={pendingModel ?? agentModels[0]} onChange={setPendingModel} />
          }
        />
        {noWorkingModel && (
          <p className="text-center text-xs text-muted-foreground">
            <ModelSettingsHint link="Manage models" ask="Ask an admin to enable a model" />
          </p>
        )}
        <StudyTypeTiles value={studyType} onChange={setStudyType} />
      </div>
    </div>
  )
}
