/**
 * Thumbs on a completed assistant turn, server mode only. A filled thumb is
 * its own confirmation, no toast, and clicking it again clears the rating.
 * Thumbs-down opens a popover for optional chips and a comment before it
 * rates, since a bad rating is worth a reason.
 */
import { useState } from "react"
import { ThumbsDown, ThumbsUp } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Field, FieldLabel } from "@/components/ui/field"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Textarea } from "@/components/ui/textarea"
import { Toggle } from "@/components/ui/toggle"
import type { FeedbackTag } from "@/lib/api/types"
import { useClearRating, useRateMessage } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"
import { FEEDBACK_CHIPS } from "./chips"

export function TurnFeedback({
  sessionId,
  messageId,
  rating,
}: {
  sessionId: string
  messageId: string
  rating: 1 | -1 | null | undefined
}) {
  const { deploymentMode } = useAuth()
  const rate = useRateMessage(sessionId)
  const clear = useClearRating(sessionId)
  const [open, setOpen] = useState(false)
  const [tags, setTags] = useState<FeedbackTag[]>([])
  const [comment, setComment] = useState("")

  // Hooks run unconditionally above. Only the render bails out in local mode.
  if (deploymentMode !== "server") return null

  // The optimistic mutation writes straight into the cached message list
  // (see queries/feedback.ts), so the `rating` prop is already the pressed
  // state's one source of truth during a mutation, not just after it settles.
  const current = rating ?? null
  const up = current === 1
  const down = current === -1

  const toggleTag = (id: FeedbackTag) =>
    setTags((prev) => (prev.includes(id) ? prev.filter((t) => t !== id) : [...prev, id]))

  const send = () => {
    rate.mutate({ messageId, rating: -1, tags, comment: comment.trim() || undefined })
    setOpen(false)
    setTags([])
    setComment("")
  }

  return (
    <>
      <IconButton
        label="Good answer"
        variant="muted"
        size="icon-xs"
        aria-pressed={up}
        onClick={() => (up ? clear.mutate({ messageId }) : rate.mutate({ messageId, rating: 1 }))}
      >
        <ThumbsUp className={cn("size-3.5", up && "fill-current")} />
      </IconButton>
      <Popover
        open={open}
        onOpenChange={(next) => {
          // A filled thumbs-down clears instead of reopening the popover on it.
          if (next && down) {
            clear.mutate({ messageId })
            return
          }
          setOpen(next)
        }}
      >
        <PopoverTrigger
          render={
            <IconButton label="Bad answer" variant="muted" size="icon-xs" aria-pressed={down} />
          }
        >
          <ThumbsDown className={cn("size-3.5", down && "fill-current")} />
        </PopoverTrigger>
        <PopoverContent align="end" className="w-80 gap-3 p-3.5">
          <div
            role="group"
            aria-labelledby={`turn-feedback-${messageId}-label`}
            className="flex flex-col gap-2"
          >
            <span id={`turn-feedback-${messageId}-label`} className="text-sm font-medium">
              What went wrong?
            </span>
            <div className="flex flex-wrap gap-1.5">
              {FEEDBACK_CHIPS.map((chip) => (
                <Toggle
                  key={chip.id}
                  variant="outline"
                  size="sm"
                  shape="pill"
                  pressed={tags.includes(chip.id)}
                  onPressedChange={() => toggleTag(chip.id)}
                >
                  {chip.label}
                </Toggle>
              ))}
            </div>
          </div>
          <Field>
            <FieldLabel htmlFor={`turn-feedback-${messageId}-comment`}>
              Comment <span className="font-normal text-muted-foreground">(optional)</span>
            </FieldLabel>
            <Textarea
              id={`turn-feedback-${messageId}-comment`}
              maxLength={4000}
              value={comment}
              onChange={(e) => setComment(e.target.value)}
            />
          </Field>
          <div className="flex items-center gap-3">
            <p className="flex-1 text-2xs text-muted-foreground">
              Shares this chat with the operator.
            </p>
            <Button size="sm" onClick={send}>
              Send feedback
            </Button>
          </div>
        </PopoverContent>
      </Popover>
    </>
  )
}
