import { ArrowUp, Mic, Plus, Square } from "lucide-react"
import { useEffect, useRef } from "react"
import type { FormEvent, KeyboardEvent, ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import type { OutgoingMessage } from "@/lib/api/queries"
import { cn } from "@/lib/utils"

interface PromptInputProps {
  onSubmit: (message: OutgoingMessage) => void
  status: "ready" | "streaming"
  onStop: () => void
  value: string
  onChange: (v: string) => void
  disabled?: boolean
  placeholder?: string
  className?: string
  autoFocus?: boolean
  /** Bumped by the parent to put the caret back in the box, e.g. after a tile seeded the text. */
  focusSignal?: number
  /** Rendered in the toolbar's right cluster, before the send/stop button. */
  modelSlot?: ReactNode
  /**
   * Stacks the box over what is tucked under it (the landing's study-type
   * panel): an opaque fill and a deeper shadow cast down onto that surface.
   */
  elevated?: boolean
}

/**
 * Chat composer. A glass rounded box with the textarea on top and a toolbar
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
  focusSignal,
  modelSlot,
  elevated,
}: PromptInputProps) {
  const streaming = status === "streaming"
  const canSubmit = !disabled && !streaming && value.trim().length > 0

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
  useEffect(() => {
    if (focusSignal) textareaRef.current?.focus()
  }, [focusSignal])

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // IME candidate selection also fires Enter, so let composition finish first.
    if (event.nativeEvent.isComposing) return
    if (event.key !== "Enter" || event.shiftKey || event.defaultPrevented) return
    submit(event)
  }

  return (
    <div className={cn("relative", elevated && "z-10", className)}>
      <form
        data-slot="ai-prompt-input"
        onSubmit={submit}
        className={cn(
          "flex flex-col gap-1.5 rounded-2xl border border-border p-1.5 focus-within:border-ring focus-within:ring-2 focus-within:ring-ring",
          elevated
            ? "bg-background shadow-[0_6px_14px_-4px_oklch(0_0_0/0.16),0_2px_4px_oklch(0_0_0/0.06)]"
            : "bg-background/80 shadow-sm backdrop-blur",
        )}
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
          <Button
            type="button"
            size="icon"
            variant="ghost"
            aria-label="Attach"
            className="rounded-full text-muted-foreground"
          >
            <Plus />
          </Button>
          <Button
            type="button"
            size="icon"
            variant="ghost"
            aria-label="Dictate"
            className="rounded-full text-muted-foreground"
          >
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
          </div>
        </div>
      </form>
    </div>
  )
}

export { PromptInput }
