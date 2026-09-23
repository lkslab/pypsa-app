import { useState } from "react"
import { X } from "lucide-react"
import { PromptInput } from "@/components/ai-elements/prompt-input"
import { Badge } from "@/components/ui/badge"
import { createAgentSession, showApiError, useReport } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"
import { useFocusedReportId } from "@/stores/tabs"
import { ModelPicker } from "./ModelPicker"
import { SUGGESTIONS } from "./suggestions"

/**
 * The no-session hero (Direction A): a centered heading, the composer, opener
 * chips and the model picker. There is no session yet, so the first send creates
 * one with the model chosen here, then hands both back to the parent, which swaps
 * in the conversation. Picking a chip only loads the composer, the reader sends.
 */
export function NewChatComposer({
  projectId,
  onStarted,
}: {
  projectId: string
  onStarted: (sessionId: string, firstMessage: string) => void
}) {
  const { agentModels } = useAuth()
  const [input, setInput] = useState("")
  const [pendingModel, setPendingModel] = useState<string | null>(null)
  const [sending, setSending] = useState(false)

  // The id most recently dismissed by this composer instance. Comparing it
  // against the currently focused report (rather than clearing it on an
  // effect) re-arms the chip for free the moment a different report tab is
  // focused, since a fresh id can never equal a stale dismissal.
  const focusedReportId = useFocusedReportId()
  const [dismissedReportId, setDismissedReportId] = useState<string | undefined>(undefined)
  const boundReportId = focusedReportId && focusedReportId !== dismissedReportId ? focusedReportId : undefined
  const { data: boundReport } = useReport(boundReportId)

  const submit = async (text: string) => {
    setSending(true)
    try {
      const model = pendingModel && pendingModel !== agentModels[0] ? pendingModel : null
      const session = boundReportId
        ? await createAgentSession(projectId, model, boundReportId)
        : await createAgentSession(projectId, model)
      setInput("")
      onStarted(session.id, text)
    } catch (error) {
      // Keep the text so a failed create does not lose what was typed.
      showApiError(error)
      setSending(false)
    }
  }

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col items-stretch justify-center gap-6 px-6">
        <h2 className="text-center text-2xl font-semibold">Where would you like to start?</h2>
        {boundReportId && (
          <div className="flex justify-center">
            <Badge variant="secondary" className="h-7 gap-1.5 rounded-full px-2.5 text-xs">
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
          onChange={setInput}
          onSubmit={submit}
          status="ready"
          onStop={() => {}}
          disabled={sending}
          placeholder="Ask about your networks…"
          autoFocus
          modelSlot={
            <ModelPicker value={pendingModel ?? agentModels[0]} onChange={setPendingModel} />
          }
        />
        <OpenerChips onPick={setInput} className="justify-center" />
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
