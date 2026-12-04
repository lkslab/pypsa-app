import { ArrowUp, Mic, Plus, Square } from "lucide-react"
import { useEffect, useRef } from "react"
import type { FormEvent, KeyboardEvent, ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import type { OutgoingMessage } from "@/lib/api/queries"
import { cn } from "@/lib/utils"

interface PromptInputProps {
  onSubmit: (message: Omit<OutgoingMessage, "context">) => void
  status: "ready" | "streaming"
  onStop: () => void
  value: string
  onChange: (v: string) => void
  disabled?: boolean
  placeholder?: string
  className?: string
  autoFocus?: boolean
  /** Rendered in the toolbar's right cluster, before the send/stop button. */
  modelSlot?: ReactNode
  /** Lets Send fire on empty text, for a turn that carries no words of its own. */
  allowEmpty?: boolean
}

/**
 * Chat composer. A glass box with the textarea on top and a toolbar
 * below: attach/dictate affordances on the left, the model picker and the
 * send button on the right. Enter sends, Shift+Enter breaks the line, and the
 * send button turns into a stop button for as long as a turn is streaming.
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
  modelSlot,
  allowEmpty = false,
}: PromptInputProps) {
  const streaming = status === "streaming"
  const canSubmit = !disabled && !streaming && (value.trim().length > 0 || allowEmpty)

  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const wasDisabled = useRef(false)
  useEffect(() => {
    // The browser drops focus from a textarea that goes disabled (a send's
    // pending blip), so give it back when the blip ends, unless the user
    // parked focus elsewhere meanwhile.
    if (wasDisabled.current && !disabled && document.activeElement === document.body) {
      textareaRef.current?.focus()
    }
    wasDisabled.current = Boolean(disabled)
  }, [disabled])

  function submit(event: FormEvent) {
    event.preventDefault()
    if (!canSubmit) return
    onSubmit({ content: value.trim() })
  }

  // Native autoFocus only acts at mount; a kept-mounted pane gaining it later needs a nudge.
  useEffect(() => {
    if (autoFocus) textareaRef.current?.focus()
  }, [autoFocus])

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // IME candidate selection also fires Enter, so let composition finish first.
    if (event.nativeEvent.isComposing) return
    if (event.key !== "Enter" || event.shiftKey || event.defaultPrevented) return
    submit(event)
  }

  return (
    <div className={cn("relative", className)}>
      <form
        data-slot="ai-prompt-input"
        onSubmit={submit}
        className="flex flex-col gap-1.5 border border-border bg-background/80 p-1.5 shadow-sm backdrop-blur has-[textarea:focus]:border-ring has-[textarea:focus]:ring-2 has-[textarea:focus]:ring-ring"
      >
        <Textarea
          ref={textareaRef}
          data-slot="ai-prompt-input-textarea"
          value={value}
          rows={1}
          disabled={disabled}
          placeholder={placeholder}
          autoFocus={autoFocus}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={handleKeyDown}
          className="max-h-48 min-h-8 resize-none border-transparent bg-transparent px-2 py-1.5 text-sm focus-visible:border-transparent focus-visible:ring-0 md:text-sm dark:bg-transparent"
        />
        <div className="flex items-center gap-1">
          {/* Visual stubs: the affordances are discoverable before the features
              behind them (file upload, dictation) are wired up. */}
          <Button type="button" size="icon" variant="muted" shape="pill" aria-label="Attach">
            <Plus />
          </Button>
          <Button type="button" size="icon" variant="muted" shape="pill" aria-label="Dictate">
            <Mic />
          </Button>
          <div className="ml-auto flex items-center gap-1">
            {modelSlot}
            {streaming ? (
              <Button
                data-slot="ai-prompt-input-stop"
                type="button"
                size="icon"
                variant="secondary"
                shape="pill"
                aria-label="Stop"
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
                shape="pill"
                disabled={!canSubmit}
              >
                <ArrowUp />
              </Button>
            )}
          </div>
        </div>
      </form>
    </div>
  )
}

export { PromptInput }
