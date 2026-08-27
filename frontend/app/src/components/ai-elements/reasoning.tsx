import { Brain, ChevronDown } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Response } from "@/components/ai-elements/response"
import { Shimmer } from "@/components/ai-elements/shimmer"
import { cn } from "@/lib/utils"

// Give the reader a moment to notice the block before it folds itself away.
const AUTO_CLOSE_DELAY = 1000

interface ReasoningProps {
  content: string
  streaming?: boolean
  durationMs?: number
  className?: string
}

/** Thinking message for a still-streaming block, a duration once it lands. */
function thinkingLabel(streaming: boolean, durationMs?: number) {
  if (streaming) return <Shimmer>Thinking…</Shimmer>
  if (durationMs === undefined) return <span>Thought for a few seconds</span>
  return <span>Thought for {Math.max(1, Math.round(durationMs / 1000))} seconds</span>
}

/**
 * A collapsible thought block. Ported from Vercel AI Elements onto Base UI and
 * our OpenAPI parts, dropping the `motion` and `streamdown` couplings. Opens
 * while streaming and folds itself shortly after the stream ends.
 */
function Reasoning({ content, streaming = false, durationMs, className }: ReasoningProps) {
  const [open, setOpen] = useState(streaming)
  const hasStreamed = useRef(streaming)

  useEffect(() => {
    if (streaming) {
      hasStreamed.current = true
      setOpen(true)
      return
    }
    if (!hasStreamed.current) return
    const timer = setTimeout(() => setOpen(false), AUTO_CLOSE_DELAY)
    return () => clearTimeout(timer)
  }, [streaming])

  if (!content && !streaming) return null

  return (
    <Collapsible
      data-slot="ai-reasoning"
      open={open}
      onOpenChange={setOpen}
      className={cn("w-full", className)}
    >
      <CollapsibleTrigger className="flex w-full items-center gap-2 py-0.5 text-xs text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset">
        <Brain className="size-3.5 shrink-0" />
        {thinkingLabel(streaming, durationMs)}
        <ChevronDown
          className={cn("size-3.5 shrink-0 transition-transform", open && "rotate-180")}
        />
      </CollapsibleTrigger>
      <CollapsibleContent className="pt-1 pl-1 text-sm text-muted-foreground">
        <Response>{content}</Response>
      </CollapsibleContent>
    </Collapsible>
  )
}

export { Reasoning }
export type { ReasoningProps }
