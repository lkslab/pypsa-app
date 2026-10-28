import { ArrowDown } from "lucide-react"
import type { ReactNode } from "react"
import { StickToBottom, useStickToBottomContext } from "use-stick-to-bottom"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

interface ConversationProps {
  className?: string
  children?: ReactNode
}

/**
 * Scroll surface for a chat log. Follows the bottom while content streams and
 * releases the moment the reader scrolls up.
 */
function Conversation({ className, children }: ConversationProps) {
  return (
    <StickToBottom
      data-slot="ai-conversation"
      initial="smooth"
      resize="smooth"
      className={cn("relative min-h-0 flex-1", className)}
    >
      {children}
      <ScrollToBottomButton />
    </StickToBottom>
  )
}

/**
 * The live region, scoped to the messages so scroll chrome stays unannounced.
 * The scroller is the messages' containing block: an absolutely placed piece
 * of a message (a card's sr-only label) otherwise lands against the
 * conversation's frame and stretches the panel around it into a second
 * scrollbar.
 */
function ConversationContent({ className, children }: ConversationProps) {
  return (
    <StickToBottom.Content
      data-slot="ai-conversation-content"
      scrollClassName="relative"
      role="log"
      className={cn("flex flex-col gap-4 p-4", className)}
    >
      {children}
    </StickToBottom.Content>
  )
}

/** Jump back to the live end, only offered once the reader has left it. */
function ScrollToBottomButton() {
  const { isAtBottom, scrollToBottom } = useStickToBottomContext()
  if (isAtBottom) return null

  return (
    <Button
      data-slot="ai-conversation-scroll-button"
      variant="outline"
      size="icon-sm"
      aria-label="Scroll to bottom"
      className="absolute bottom-4 left-1/2 -translate-x-1/2 rounded-full shadow-md"
      onClick={() => scrollToBottom()}
    >
      <ArrowDown />
    </Button>
  )
}

export { Conversation, ConversationContent }
