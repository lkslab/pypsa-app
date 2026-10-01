import { createContext, useContext } from "react"
import type { ReactNode } from "react"
import { cn } from "@/lib/utils"

type MessageRole = "user" | "assistant"

const RoleContext = createContext<MessageRole>("assistant")

interface MessageProps {
  from: MessageRole
  className?: string
  children?: ReactNode
}

/** One turn. User turns sit right, assistant turns run the full width. */
function Message({ from, className, children }: MessageProps) {
  return (
    <RoleContext.Provider value={from}>
      <div
        data-slot="ai-message"
        data-from={from}
        className={cn(
          "flex w-full",
          from === "user" ? "justify-end" : "justify-start",
          className
        )}
      >
        {children}
      </div>
    </RoleContext.Provider>
  )
}

interface MessageContentProps {
  className?: string
  children?: ReactNode
}

/**
 * Turn body. The user gets a contained chip, the assistant unboxed prose on the
 * page background. The rounding is spelled out because the app zeroes
 * `rounded-sm` through `rounded-xl`.
 */
function MessageContent({ className, children }: MessageContentProps) {
  const role = useContext(RoleContext)

  return (
    <div
      data-slot="ai-message-content"
      className={cn(
        "min-w-0 text-sm leading-relaxed",
        role === "user"
          ? "max-w-[80%] rounded-2xl bg-primary/10 px-3.5 py-2 text-foreground dark:bg-primary/16"
          : "w-full",
        className
      )}
    >
      {children}
    </div>
  )
}

export { Message, MessageContent }
