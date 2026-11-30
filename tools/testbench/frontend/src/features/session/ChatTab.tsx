/**
 * The session page's Chat tab, rendering the conversation from `useMessages`,
 * one bubble per message with its parts rendered as text, a tool-call/run-ref
 * pill, a change-card summary line, or a labelled pill for a chart, report,
 * ask or answer part.
 */
import { Badge } from "@/components/ui/badge"
import type { AgentMessage, MessagePart } from "@/lib/api/queries"
import { useMessages } from "@/lib/api/queries"
import { cn } from "@/lib/utils"

interface ChatTabProps {
  sessionId: string
}

function shortSha(sha: string): string {
  return sha.slice(0, 7)
}

function PartView({ part }: { part: MessagePart }) {
  switch (part.type) {
    case "text":
      return part.text ? <p className="text-sm whitespace-pre-wrap">{part.text}</p> : null
    case "tool-call":
    case "run-ref":
      return (
        <Badge variant="outline" className="w-fit">
          {part.name}
        </Badge>
      )
    case "change-card":
      return (
        <p className="text-xs text-muted-foreground">
          {part.files.length} file{part.files.length === 1 ? "" : "s"}, {shortSha(part.from_tree)} →{" "}
          {shortSha(part.to_tree)}
        </p>
      )
    case "chart":
    case "chart-ref":
      return (
        <Badge variant="outline" className="w-fit">
          {part.type}: {part.title}
        </Badge>
      )
    case "report-ref":
      return (
        <Badge variant="outline" className="w-fit">
          report: {part.name}
        </Badge>
      )
    case "ask":
      return (
        <Badge variant="outline" className="w-fit">
          ask: {part.questions.length} question{part.questions.length === 1 ? "" : "s"}
        </Badge>
      )
    case "answer":
      return (
        <Badge variant="outline" className="w-fit">
          answer: {part.key} = {part.values.join(", ")}
        </Badge>
      )
    default:
      return null
  }
}

function StatusChip({ status }: { status: AgentMessage["status"] }) {
  if (status === "complete") return null
  return (
    <Badge variant={status === "error" ? "destructive" : "outline"} className="w-fit">
      {status}
    </Badge>
  )
}

export function ChatTab({ sessionId }: ChatTabProps) {
  const { data: messages, isPending } = useMessages(sessionId)

  if (isPending) {
    return <p className="p-4 text-sm text-muted-foreground">Loading chat…</p>
  }
  if (!messages || messages.length === 0) {
    return <p className="p-4 text-sm text-muted-foreground">No messages yet.</p>
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-auto p-4">
      {messages.map((message) => {
        const rightAligned = message.role !== "assistant"
        return (
          <div key={message.id} className={cn("flex flex-col gap-1", rightAligned ? "items-end" : "items-start")}>
            <div
              className={cn(
                "flex max-w-[80%] flex-col gap-1.5 rounded-lg px-3 py-2",
                rightAligned ? "bg-muted text-muted-foreground" : "",
              )}
            >
              {message.role === "event" && <span className="text-xs font-medium">resume</span>}
              {message.parts.map((part, i) => (
                <PartView key={i} part={part} />
              ))}
            </div>
            <StatusChip status={message.status} />
          </div>
        )
      })}
    </div>
  )
}
