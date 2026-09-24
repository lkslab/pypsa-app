import type { ComponentProps } from "react"
import { cn } from "@/lib/utils"

/** Shared outer shell for a chat-rendered card: change cards, monitor cards,
 * subagent output cards and chart frames all sit on the same rounded, bordered
 * surface so they read as one family in the chat pane. */
export function EmbedCard({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("rounded-lg border border-border bg-card", className)} {...props} />
}
