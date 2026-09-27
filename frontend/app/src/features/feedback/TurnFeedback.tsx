/**
 * Thumbs on a completed assistant turn, server mode only - local mode stores
 * no feedback. A filled thumb is its own confirmation, no toast, and clicking
 * a filled thumb clears the rating. Thumbs-down opens a small popover for
 * optional chips and a comment before it rates, since a bad rating is worth a
 * reason; switching from up to down goes through the same popover, the PUT
 * replaces the row either way.
 */
import { useState } from "react"
import { ThumbsDown, ThumbsUp } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Textarea } from "@/components/ui/textarea"
import { Toggle } from "@/components/ui/toggle"
import type { FeedbackTag } from "@/lib/api/client"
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

  // Hooks run unconditionally above; only the render bails out in local mode.
  if (deploymentMode !== "server") return null

  // While a mutation is in flight its own variables are the truest read of
  // what the thumb should show - the `rating` prop only catches up once the
  // invalidated message list refetches.
  const current = rate.isPending ? rate.variables.rating : clear.isPending ? null : (rating ?? null)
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
          render={<IconButton label="Bad answer" variant="muted" size="icon-xs" aria-pressed={down} />}
        >
          <ThumbsDown className={cn("size-3.5", down && "fill-current")} />
        </PopoverTrigger>
        <PopoverContent align="end" className="w-72">
          <div className="flex flex-wrap gap-1.5">
            {FEEDBACK_CHIPS.map((chip) => (
              <Toggle
                key={chip.id}
                size="sm"
                pressed={tags.includes(chip.id)}
                onPressedChange={() => toggleTag(chip.id)}
              >
                {chip.label}
              </Toggle>
            ))}
          </div>
          <Textarea
            placeholder="What went wrong? (optional)"
            maxLength={4000}
            value={comment}
            onChange={(e) => setComment(e.target.value)}
          />
          <p className="text-2xs text-muted-foreground">
            Rating shares this conversation with the operator.
          </p>
          <Button size="sm" onClick={send}>
            Send
          </Button>
        </PopoverContent>
      </Popover>
    </>
  )
}
