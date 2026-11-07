import { useEffect, useRef, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { X } from "lucide-react"
import { PromptInput } from "./PromptInput"
import { Badge } from "@/components/ui/badge"
import {
  createAgentSession,
  sendAgentMessage,
  showApiError,
  useCreateProject,
  useReport,
  type OutgoingMessage,
} from "@/lib/api/queries"
import type { SkillName } from "@/lib/api/types"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"
import {
  clearChatDraft,
  newChatDraftKey,
  peekChatDraft,
  sessionDraftKey,
  stashChatDraft,
} from "./drafts"
import { useFocusedDescriptor } from "@/workspace"
import { ModelPicker } from "./ModelPicker"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { useActiveSessions } from "./sessions"
import { SUGGESTIONS } from "./suggestions"

/**
 * The no-session hero, a centered heading, the composer, opener chips and the
 * model picker. There is no session yet, so the first send creates one with
 * the model chosen here, posts the message to it, makes it the project's
 * active session, then calls `onStarted`. A failed post is toasted and the
 * text is left as the new session's draft for the pane to offer again.
 * Picking a chip only loads the composer, the reader sends.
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
  const [skill, setSkill] = useState<SkillName | null>(null)
  const [pendingModel, setPendingModel] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  useEffect(() => {
    onSendingChange?.(sending)
  }, [sending, onSendingChange])
  const createProject = useCreateProject()
  // A retry after a failed session create must not make a second project.
  // Once the first send's own create succeeds, its id is kept here and
  // reused rather than asking createProject again.
  const createdProjectId = useRef<string | null>(null)

  // The id most recently dismissed by this composer instance. Comparing it
  // against the currently focused report (rather than clearing it on an
  // effect) re-arms the chip for free the moment a different report tab is
  // focused, since a fresh id can never equal a stale dismissal.
  const focused = useFocusedDescriptor()
  const focusedReportId = focused?.kind === "report" ? focused.reportId : undefined
  const [dismissedReportId, setDismissedReportId] = useState<string | undefined>(undefined)
  const boundReportId =
    focusedReportId && focusedReportId !== dismissedReportId ? focusedReportId : undefined
  const { data: boundReport } = useReport(boundReportId)

  const qc = useQueryClient()
  const setActiveSession = useActiveSessions((s) => s.setActiveSession)

  const submit = async (message: OutgoingMessage) => {
    setSending(true)
    let resolvedProjectId = projectId ?? createdProjectId.current ?? undefined
    try {
      if (!resolvedProjectId) {
        resolvedProjectId = (await createProject.mutateAsync({})).id
        createdProjectId.current = resolvedProjectId
      }
      const model = pendingModel && pendingModel !== agentModels[0] ? pendingModel : null
      const session = boundReportId
        ? await createAgentSession(qc, resolvedProjectId, model, boundReportId)
        : await createAgentSession(qc, resolvedProjectId, model)
      try {
        await sendAgentMessage(session.id, message)
      } catch (error) {
        showApiError(error)
        stashChatDraft(sessionDraftKey(session.id), message.content)
      }
      setActiveSession(resolvedProjectId, session.id)
      setInput("")
      setSkill(null)
      if (draftKey) clearChatDraft(draftKey)
      onStarted?.(resolvedProjectId)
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
        {boundReportId && (
          <div className="flex justify-center">
            <Badge variant="secondary" size="lg">
              {boundReport?.name ?? "Report"}
              <button
                type="button"
                aria-label="Unbind report"
                onClick={() => setDismissedReportId(boundReportId)}
                className="rounded-full p-0.5 hover:bg-foreground/10"
              >
                <X className="size-3" />
              </button>
            </Badge>
          </div>
        )}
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
          placeholder={noWorkingModel ? "No working model yet" : "Ask about your networks…"}
          autoFocus
          modelSlot={
            <ModelPicker value={pendingModel ?? agentModels[0]} onChange={setPendingModel} />
          }
        />
        {noWorkingModel && (
          <p className="text-center text-xs text-muted-foreground">
            <ModelSettingsHint link="Manage models" ask="Ask an admin to enable a model" />
          </p>
        )}
        <OpenerChips onPick={changeInput} className="justify-center" />
      </div>
    </div>
  )
}

/** The opener chips. Picking one only loads the composer, the reader still
 * decides whether to send it. */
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
