import { format } from "date-fns"
import { Check, CircleStop, Copy, Info, RotateCw, TriangleAlert, Unplug } from "lucide-react"
import { useState } from "react"
import { Link } from "react-router"
import { Message, MessageContent } from "@/components/ai-elements/message"
import { Reasoning } from "@/components/ai-elements/reasoning"
import { Response } from "@/components/ai-elements/response"
import { Shimmer } from "@/components/ai-elements/shimmer"
import { ToolsUsed, type ToolCallView, type ToolState } from "@/components/ai-elements/tool"
import { Button } from "@/components/ui/button"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { IconButton } from "@/components/icon-button"
import type { AgentUsage } from "@/lib/api/agent-stream"
import type { FigurePart, MessagePart } from "@/lib/api/client"
import { copyToClipboard } from "@/lib/clipboard"
import { projectPath } from "@/features/workspace/open"
import { ChangeCard } from "@/features/changes/ChangeCard"
import { RunChip } from "@/features/runs/RunChip"
import { useTabStore } from "@/stores/tabs"

/**
 * The parts the chat can render. Extends the OpenAPI `MessagePart` with the
 * reasoning and tool-approval shapes a future backend must emit.
 */
export type ExtendedPart =
  | MessagePart
  | { type: "reasoning"; content: string }
  | { type: "tool-approval"; tool_call_id: string; tool_name: string; args: Record<string, unknown> }

/** One turn, from either a persisted message or the stream in flight. */
export interface TurnView {
  id: string
  sessionId: string
  role: "user" | "assistant" | "event"
  parts: MessagePart[]
  status: "complete" | "streaming" | "error" | "cancelled" | "interrupted"
  createdAt?: string
  usage?: AgentUsage | null
  error?: string | null
}

/** Compact token count, e.g. 175,983 -> 175k. Under 1000 stays exact. */
function compactTokens(n: number): string {
  return n < 1000 ? String(n) : `${Math.floor(n / 1000)}k`
}

/** The token tooltip's text. Cached tokens only show once any were reused. */
function tokenTooltip(usage: AgentUsage): string {
  const cached =
    usage.cache_read_tokens > 0 ? ` / ${compactTokens(usage.cache_read_tokens)} cached` : ""
  return (
    `${compactTokens(usage.input_tokens + usage.output_tokens)} tokens ` +
    `(${compactTokens(usage.input_tokens)} in / ${compactTokens(usage.output_tokens)} out${cached})`
  )
}

/** The plain text of a turn, tool calls and report links left out. */
export function partsText(parts: MessagePart[]): string {
  return parts.map((p) => (p.type === "text" ? p.text : "")).join("")
}

export function ChatMessage({
  view,
  onRetry,
  isLast,
}: {
  view: TurnView
  onRetry?: () => void
  isLast?: boolean
}) {
  if (view.role === "event") return <EventMessage view={view} />

  if (view.role === "user") {
    const text = partsText(view.parts)
    return (
      <Message from="user">
        <div className="group flex max-w-[80%] flex-col items-end gap-1">
          <MessageContent className="max-w-full whitespace-pre-wrap">{text}</MessageContent>
          <TurnActions view={view} isLast={isLast} />
        </div>
      </Message>
    )
  }

  const tools = toolCalls(view)

  return (
    <Message from="assistant">
      <MessageContent className="group flex flex-col gap-1">
        <div className="flex items-center gap-2">
          <img src="/favicon.svg" alt="" className="size-5 shrink-0" />
          <span className="text-xs font-medium">Assistant</span>
        </div>
        {(view.parts as ExtendedPart[]).map((part, i) => {
          if (part.type === "tool-call" || part.type === "tool-approval") return null
          if (part.type === "reasoning")
            return (
              <Reasoning key={i} content={part.content} streaming={view.status === "streaming"} />
            )
          return <PartView key={i} part={part} sessionId={view.sessionId} />
        })}
        {view.status === "streaming" && view.parts.length === 0 && <Shimmer>Thinking…</Shimmer>}
        {view.status === "cancelled" && (
          <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <CircleStop className="size-3.5" />
            Stopped
          </div>
        )}
        {view.status === "error" && (
          <div className="flex items-center gap-2 text-xs text-destructive">
            <TriangleAlert className="size-3.5 shrink-0" />
            {view.error ?? "Something went wrong"}
            {onRetry && (
              <Button variant="outline" size="xs" onClick={onRetry}>
                <RotateCw />
                Retry
              </Button>
            )}
          </div>
        )}
        {view.status === "interrupted" && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <Unplug className="size-3.5 shrink-0" />
            Interrupted by a server restart
            {onRetry && (
              <Button variant="outline" size="xs" onClick={onRetry}>
                <RotateCw />
                Retry
              </Button>
            )}
          </div>
        )}
        <ToolsUsed calls={tools} streaming={view.status === "streaming"} />
        {(view.status === "complete" || view.status === "cancelled") && (
          <TurnActions view={view} isLast={isLast} />
        )}
      </MessageContent>
    </Message>
  )
}

/** A system event (e.g. a finished run resuming the chat). Compact and centered,
 * distinct from a user or assistant turn. Only the first line shows. Logs live
 * on the run page. */
function EventMessage({ view }: { view: TurnView }) {
  const textPart = view.parts.find((p) => p.type === "text")
  const firstLine = textPart?.text.split("\n")[0] ?? ""
  const runRefs = view.parts.filter((p) => p.type === "run-ref")
  return (
    <div className="mx-auto flex w-fit max-w-[80%] flex-col items-center gap-1.5 py-1 text-xs text-muted-foreground">
      {firstLine && <span>{firstLine}</span>}
      {runRefs.map((p, i) => (
        <RunChip key={`${p.run_id}-${i}`} runId={p.run_id} name={p.name} />
      ))}
    </div>
  )
}

/** Every tool call of the turn, in the order the agent made them. */
function toolCalls(view: TurnView): ToolCallView[] {
  return view.parts
    .filter((p) => p.type === "tool-call")
    .map((p) => ({
      name: p.name,
      args: p.args,
      summary: p.summary,
      state: toolState(p.summary, view.status),
    }))
}

/** Per-turn footer with copy, token counts and time. Always shown on the last
 * turn, revealed on hover or focus for older ones. */
function TurnActions({ view, isLast }: { view: TurnView; isLast?: boolean }) {
  const text = partsText(view.parts)
  const { usage } = view
  const [copied, setCopied] = useState(false)

  const empty = !text && !usage && !view.createdAt

  const copy = async () => {
    if (await copyToClipboard(text)) {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    }
  }

  if (empty) return null

  return (
    <div
      data-slot="ai-turn-actions"
      className={`flex items-center gap-2 text-2xs text-muted-foreground ${
        isLast ? "" : "opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100"
      }`}
    >
      {text && (
        <IconButton
          label={copied ? "Copied" : "Copy"}
          type="button"
          size="icon-xs"
          onClick={copy}
          className="text-muted-foreground"
        >
          {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
        </IconButton>
      )}
      {usage && isLast && (
        <Tooltip>
          <TooltipTrigger
            render={<span aria-label="Token usage" />}
            className="text-muted-foreground transition-colors hover:text-foreground"
          >
            <Info className="size-3.5" />
          </TooltipTrigger>
          <TooltipContent>{tokenTooltip(usage)}</TooltipContent>
        </Tooltip>
      )}
      {view.createdAt && (
        <Tooltip>
          <TooltipTrigger render={<span />}>
            {format(new Date(view.createdAt), "d MMM, HH:mm")}
          </TooltipTrigger>
          <TooltipContent>{format(new Date(view.createdAt), "d MMM yyyy, HH:mm")}</TooltipContent>
        </Tooltip>
      )}
    </div>
  )
}

/** Text, report links, run chips and figures. Tool calls are grouped a level up. */
function PartView({
  part,
  sessionId,
}: {
  part: Exclude<MessagePart, { type: "tool-call" }>
  sessionId: string
}) {
  // Chat only renders inside a workspace, which is also the only place a report
  // opens. Without a project there is nowhere to send the reader, so the name
  // stands on its own rather than as a link that goes nowhere.
  const projectId = useTabStore((s) => s.activeProjectId)
  switch (part.type) {
    case "text":
      return <Response>{part.text}</Response>
    case "run-ref":
      return <RunChip runId={part.run_id} name={part.name} />
    case "change-card":
      return <ChangeCard part={part} />
    case "figure":
      return <FigureView sessionId={sessionId} part={part} />
    case "report-ref":
      if (!projectId) return <span className="w-fit text-sm">{part.name}</span>
      return (
        <Link
          to={projectPath(projectId, { kind: "report", reportId: part.report_id })}
          className="w-fit text-sm hover:underline"
        >
          {part.name}
        </Link>
      )
    default:
      return null
  }
}

/** A figure a tool attached to the turn. Images render inline, HTML runs
 * sandboxed in an iframe so an agent-authored script cannot read the app's
 * cookies or DOM. A chat bubble can render an image too narrow to read, so
 * both kinds link out to the full-size figure in a new tab. */
function FigureView({ sessionId, part }: { sessionId: string; part: FigurePart }) {
  const src = `/api/v1/agent/sessions/${sessionId}/figures/${part.figure_id}`
  // A card can render a static png alongside an interactive html twin under the
  // same session. The image stays inline either way; Open reaches the html when
  // one exists, falling back to the figure itself when it does not.
  const openSrc = part.interactive_id
    ? `/api/v1/agent/sessions/${sessionId}/figures/${part.interactive_id}`
    : src
  return (
    <div className="flex flex-col gap-1">
      {part.media_type.startsWith("image/") ? (
        <a href={src} target="_blank" rel="noreferrer">
          <img src={src} alt={part.name} className="max-w-full rounded-md border border-border" />
        </a>
      ) : (
        <iframe
          src={src}
          title={part.name}
          sandbox="allow-scripts"
          className="h-96 w-full rounded-md border border-border"
        />
      )}
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        {part.caption && <span>{part.caption}</span>}
        <a
          href={openSrc}
          target="_blank"
          rel="noreferrer"
          className="underline underline-offset-2 hover:text-foreground"
        >
          Open
        </a>
      </div>
    </div>
  )
}

/** Empty summary means running while streaming, incomplete only if the turn stopped or failed. */
function toolState(summary: string, turnStatus: TurnView["status"]): ToolState {
  if (summary) return "done"
  if (turnStatus === "streaming") return "running"
  return turnStatus === "complete" ? "done" : "incomplete"
}
