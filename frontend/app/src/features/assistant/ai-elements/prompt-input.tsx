import { ArrowUp, Mic, Plus, Square } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import type { FormEvent, KeyboardEvent, ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { Popover, PopoverContent } from "@/components/ui/popover"
import { Textarea } from "@/components/ui/textarea"
import { Toggle } from "@/components/ui/toggle"
import type { SkillName } from "@/lib/api/client"
import type { OutgoingMessage } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { parseSkillCommand, SKILL_NAMES, SKILLS } from "../skills"

interface PromptInputProps {
  onSubmit: (message: OutgoingMessage) => void
  /** The pending skill for the next send, kept by the parent so a failed send stays armed. */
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
  /** Rendered in the toolbar's left cluster, after the attach/dictate stubs. */
  chipSlot?: ReactNode
  /** Rendered in the toolbar's right cluster, before the send/stop button. */
  modelSlot?: ReactNode
}

/**
 * Chat composer. A glass rounded box with the textarea on top and a toolbar
 * below: attach/dictate affordances and an optional chip on the left, the
 * model picker and the send button on the right. Enter sends, Shift+Enter breaks the line, and the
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
  chipSlot,
  modelSlot,
}: PromptInputProps) {
  const streaming = status === "streaming"
  const canSubmit = !disabled && !streaming && (value.trim().length > 0 || skill !== null)

  // The slash menu opens while the input is one leading `/token` prefixing a skill, and Escape closes it until the text changes.
  const token = /^\/(\S*)$/.exec(value)?.[1]
  const matches =
    token === undefined ? [] : SKILL_NAMES.filter((name) => name.startsWith(token.toLowerCase()))
  const [dismissedFor, setDismissedFor] = useState<string | null>(null)
  const [activeIndex, setActiveIndex] = useState(0)
  const menuOpen = matches.length > 0 && dismissedFor !== value && !streaming && !disabled
  const active = Math.min(activeIndex, Math.max(matches.length - 1, 0))

  function pick(name: SkillName) {
    onSkillChange(name)
    onChange("")
    textareaRef.current?.focus()
  }

  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const formRef = useRef<HTMLFormElement>(null)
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
      <Popover open={menuOpen}>
        <PopoverContent
          anchor={formRef}
          side="top"
          align="start"
          sideOffset={12}
          initialFocus={false}
          finalFocus={false}
          role="listbox"
          aria-label="Skills"
          className="w-(--anchor-width) gap-0.5 p-1"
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
        </PopoverContent>
      </Popover>
      <form
        ref={formRef}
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
          {chipSlot}
          {SKILL_NAMES.map((name) => {
            const loaded = loadedSkills.includes(name)
            const label = SKILLS[name].label
            return (
              <Toggle
                key={name}
                size="sm"
                variant="outline"
                shape="pill"
                aria-label={loaded ? `${label} on` : label}
                pressed={loaded || skill === name}
                disabled={loaded || disabled}
                onPressedChange={(on) => onSkillChange(on ? name : null)}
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
