import { ArrowUp, Mic, Plus, Square } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import type { FormEvent, KeyboardEvent, ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { Toggle } from "@/components/ui/toggle"
import type { SkillName } from "@/lib/api/client"
import { cn } from "@/lib/utils"
import { parseSkillCommand, SKILL_NAMES, SKILLS } from "../skills"

/** What one send carries: the text and the skill the user invoked with it. */
export interface PromptMessage {
  content: string
  skill: SkillName | null
}

interface PromptInputProps {
  onSubmit: (message: PromptMessage) => void
  /** The pending skill invocation for the next send, owned by the parent so a failed send keeps it armed. */
  skill: SkillName | null
  onSkillChange: (skill: SkillName | null) => void
  /** Skills the session already has loaded, which nothing unloads. */
  loadedSkills?: readonly SkillName[]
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
}

/**
 * Chat composer. A glass rounded box with the textarea on top and a toolbar
 * below: attach/dictate affordances on the left, the model picker and the
 * send button on the right. Enter sends, Shift+Enter breaks the line, and the
 * send button turns into a stop button for as long as a turn is streaming.
 */
function PromptInput({
  onSubmit,
  skill,
  onSkillChange,
  loadedSkills = [],
  status,
  onStop,
  value,
  onChange,
  disabled,
  placeholder = "Ask anything…",
  className,
  autoFocus,
  modelSlot,
}: PromptInputProps) {
  const streaming = status === "streaming"
  const canSubmit = !disabled && !streaming && (value.trim().length > 0 || skill !== null)

  // The slash menu: open while the whole input is one leading `/token` that
  // still prefixes a skill. Escape closes it until the text changes again.
  const token = /^\/(\S*)$/.exec(value)?.[1]
  const matches =
    token === undefined ? [] : SKILL_NAMES.filter((name) => name.startsWith(token.toLowerCase()))
  const [dismissedFor, setDismissedFor] = useState<string | null>(null)
  const [activeIndex, setActiveIndex] = useState(0)
  const menuOpen = matches.length > 0 && dismissedFor !== value && !streaming
  const active = Math.min(activeIndex, Math.max(matches.length - 1, 0))

  function pick(name: SkillName) {
    onSkillChange(name)
    onChange("")
    textareaRef.current?.focus()
  }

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
    // `/study rest` typed out without picking from the menu parses the same way.
    const parsed = parseSkillCommand(value.trim())
    if (parsed) onSubmit({ content: parsed.rest.trim(), skill: parsed.skill })
    else onSubmit({ content: value.trim(), skill })
  }

  // Native autoFocus only acts at mount; a kept-mounted pane gaining it later needs a nudge.
  useEffect(() => {
    if (autoFocus) textareaRef.current?.focus()
  }, [autoFocus])

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // IME candidate selection also fires Enter, so let composition finish first.
    if (event.nativeEvent.isComposing) return
    if (menuOpen) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault()
        const step = event.key === "ArrowDown" ? 1 : -1
        setActiveIndex((active + step + matches.length) % matches.length)
        return
      }
      if (event.key === "Enter" || event.key === "Tab") {
        event.preventDefault()
        pick(matches[active])
        return
      }
      if (event.key === "Escape") {
        event.preventDefault()
        setDismissedFor(value)
        return
      }
    }
    if (event.key !== "Enter" || event.shiftKey || event.defaultPrevented) return
    submit(event)
  }

  return (
    <div className={cn("relative", className)}>
      {menuOpen && (
        <div
          role="listbox"
          aria-label="Skills"
          className="absolute inset-x-0 bottom-full z-10 mb-2 flex flex-col gap-0.5 rounded-xl border border-border bg-popover p-1 text-popover-foreground shadow-md"
        >
          {matches.map((name, i) => (
            <button
              key={name}
              type="button"
              role="option"
              aria-selected={i === active}
              // mousedown would blur the textarea before the click lands
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => pick(name)}
              className={cn(
                "flex items-baseline gap-2 rounded-lg px-2 py-1.5 text-left text-sm",
                i === active && "bg-muted",
              )}
            >
              <span className="font-medium">{SKILLS[name].label}</span>
              <span className="text-xs text-muted-foreground">{SKILLS[name].description}</span>
            </button>
          ))}
        </div>
      )}
      <form
        data-slot="ai-prompt-input"
        onSubmit={submit}
        className="flex flex-col gap-1.5 rounded-2xl border border-border bg-background/80 p-1.5 shadow-sm backdrop-blur focus-within:border-ring focus-within:ring-2 focus-within:ring-ring"
      >
        <Textarea
          ref={textareaRef}
          data-slot="ai-prompt-input-textarea"
          value={value}
          rows={1}
          disabled={disabled}
          placeholder={placeholder}
          autoFocus={autoFocus}
          onChange={(event) => {
            setActiveIndex(0)
            onChange(event.target.value)
          }}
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
          {SKILL_NAMES.map((name) => {
            const loaded = loadedSkills.includes(name)
            const label = SKILLS[name].label
            return (
              <Toggle
                key={name}
                size="sm"
                variant="outline"
                aria-label={loaded ? `${label} on` : label}
                pressed={loaded || skill === name}
                disabled={loaded || disabled}
                onPressedChange={(on) => onSkillChange(on ? name : null)}
                className="rounded-full text-muted-foreground"
              >
                {loaded ? `${label} on` : label}
              </Toggle>
            )
          })}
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
