import { useState } from "react"
import { PromptInput } from "@/components/ai-elements/prompt-input"
import { createAgentSession, showApiError } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"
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

  const submit = async (text: string) => {
    setSending(true)
    try {
      const model = pendingModel && pendingModel !== agentModels[0] ? pendingModel : null
      const session = await createAgentSession(projectId, model)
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
