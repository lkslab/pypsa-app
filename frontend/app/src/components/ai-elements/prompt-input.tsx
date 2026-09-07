import { ArrowUp, Square } from "lucide-react"
import type { FormEvent, KeyboardEvent } from "react"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { cn } from "@/lib/utils"

interface PromptInputProps {
  onSubmit: (text: string) => void
  status: "ready" | "streaming"
  onStop: () => void
  value: string
  onChange: (v: string) => void
  disabled?: boolean
  placeholder?: string
  className?: string
  autoFocus?: boolean
}

/**
 * Chat composer. Enter sends, Shift+Enter breaks the line, and the send button
 * turns into a stop button for as long as a turn is streaming.
 */
function PromptInput({
  onSubmit,
  status,
  onStop,
  value,
  onChange,
  disabled,
  placeholder = "Ask anything…",
  className,
  autoFocus,
}: PromptInputProps) {
  const streaming = status === "streaming"
  const canSubmit = !disabled && !streaming && value.trim().length > 0

  function submit(event: FormEvent) {
    event.preventDefault()
    if (!canSubmit) return
    onSubmit(value.trim())
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // IME candidate selection also fires Enter, so let composition finish first.
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return
    submit(event)
  }

  return (
    <form
      data-slot="ai-prompt-input"
      onSubmit={submit}
      className={cn(
        "flex items-end gap-2 rounded-2xl border border-border bg-background p-1.5 focus-within:border-ring focus-within:ring-2 focus-within:ring-ring",
        className
      )}
    >
      <Textarea
        data-slot="ai-prompt-input-textarea"
        value={value}
        rows={1}
        disabled={disabled}
        placeholder={placeholder}
        autoFocus={autoFocus}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={handleKeyDown}
        className="max-h-48 min-h-8 flex-1 resize-none border-transparent bg-transparent px-2 py-1.5 text-sm focus-visible:border-transparent focus-visible:ring-0 md:text-sm dark:bg-transparent"
      />
      {streaming ? (
        <Button
          data-slot="ai-prompt-input-stop"
          type="button"
          size="icon"
          variant="secondary"
          aria-label="Stop"
          className="rounded-full"
          onClick={onStop}
        >
          <Square className="fill-current" />
        </Button>
      ) : (
        <Button
          data-slot="ai-prompt-input-submit"
          type="submit"
          size="icon"
          aria-label="Send"
          className="rounded-full"
          disabled={!canSubmit}
        >
          <ArrowUp />
        </Button>
      )}
    </form>
  )
}

export { PromptInput }
