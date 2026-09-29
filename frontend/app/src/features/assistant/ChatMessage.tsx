import { format } from "date-fns"
import {
  Bot,
  Check,
  CircleStop,
  Copy,
  Download,
  ExternalLink,
  Info,
  RotateCw,
  TriangleAlert,
  Unplug,
  Workflow,
} from "lucide-react"
import { memo, useEffect, useRef, useState } from "react"
import { Message, MessageContent } from "./ai-elements/message"
import { Reasoning } from "./ai-elements/reasoning"
import { Response } from "./ai-elements/response"
import { Shimmer } from "./ai-elements/shimmer"
import { ToolsUsed, type ToolCallView, type ToolState } from "./ai-elements/tool"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { hideTrailingRef } from "@/components/references/remark-entity-refs"
import { IconButton } from "@/components/icon-button"
import type { AgentUsage } from "@/lib/api/agent-stream"
import type { FigurePart, MessagePart } from "@/lib/api/client"
import { copyToClipboard } from "@/lib/clipboard"
import { compactTokens } from "@/lib/format"
import { cn } from "@/lib/utils"
import { ChangeCard } from "@/features/changes"
import { TurnFeedback } from "@/features/feedback"
import { useAuth } from "@/stores/auth"
import { RunChip } from "@/features/runs"
import { CHART_PILL_HOVER_REVEAL_CLASSES, CHART_PILL_ROOT_CLASSES, ChartFrame } from "@/features/reports"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { ChatChart } from "./ChatChart"
import { dispatchedAgent, subagentLabel } from "./context"
import { FigureCard } from "./FigureCard"
import { FieldLines, OutputCard } from "./OutputCard"
import { SubagentChip } from "./SubagentChip"
import { dispatchTarget, parseEnvelope } from "./subagent"
import { TaskChip } from "./TaskChip"
import { partsText, type ExtendedPart, type TurnView } from "./turn"

/** The token tooltip's text. Cached tokens only show once any were reused. */
function tokenTooltip(usage: AgentUsage): string {
  const cached =
    usage.cache_read_tokens > 0 ? ` / ${compactTokens(usage.cache_read_tokens)} cached` : ""
  return (
    `${compactTokens(usage.input_tokens + usage.output_tokens)} tokens ` +
    `(${compactTokens(usage.input_tokens)} in / ${compactTokens(usage.output_tokens)} out${cached})`
  )
}

/** Memoized so a stream flush that only changes the live turn's props leaves
 * every other message's subtree untouched - the caller (ChatPane, SubagentView)
 * is responsible for handing it the same `view`/`onRetry` identity across
 * renders where nothing about that message changed. */
export const ChatMessage = memo(function ChatMessage({
  view,
  onRetry,
  isLast,
  label,
}: {
  view: TurnView
  onRetry?: () => void
  isLast?: boolean
  /** When set, the header shows the subagent mark and this label instead of favicon + "Assistant". */
  label?: string
}) {
  if (view.role === "event") return <EventMessage view={view} />

  if (view.role === "user") {
    const text = partsText(view.parts)
    return (
      <Message from="user">
        <div className="group flex max-w-80p flex-col items-end gap-1">
          <MessageContent className="max-w-full whitespace-pre-wrap">{text}</MessageContent>
          <TurnActions view={view} isLast={isLast} />
        </div>
      </Message>
    )
  }

  return <AssistantMessage view={view} onRetry={onRetry} isLast={isLast} label={label} />
})

/** An assistant turn: its parts, then the tools it used, folded. The header
 * names every subagent the turn dispatched in-process; a tag unfolds the tool
 * list, where the dispatch and the subagent's own calls sit. A child-session
 * dispatch instead renders as a link to that session's transcript. */
function AssistantMessage({
  view,
  onRetry,
  isLast,
  label,
}: {
  view: TurnView
  onRetry?: () => void
  isLast?: boolean
  label?: string
}) {
  const activeProjectId = useTabStore((s) => s.activeProjectId)
  const openSubagent = useWorkspaceLayout((s) => s.openSubagent)
  const [toolsOpen, setToolsOpen] = useState(false)
  const tools = toolCalls(view, activeProjectId, openSubagent)
  const lastTextIndex = view.parts.reduce((last, p, i) => (p.type === "text" ? i : last), -1)

  return (
    <Message from="assistant">
      <MessageContent className="group flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          {label ? (
            <>
              <Workflow className="size-4 shrink-0 text-muted-foreground" />
              <span className="text-xs font-medium">{label}</span>
            </>
          ) : (
            <>
              <img src="/favicon.svg" alt="" className="size-5 shrink-0" />
              <span className="text-xs font-medium">Assistant</span>
            </>
          )}
          {dispatches(tools).map((d) => (
            <DispatchTag key={d.agent} {...d} onClick={() => setToolsOpen(true)} />
          ))}
        </div>
        {(view.parts as ExtendedPart[]).map((part, i) => {
          if (part.type === "tool-call" || part.type === "tool-approval") return null
          if (part.type === "reasoning")
            return (
              <Reasoning key={i} content={part.content} streaming={view.status === "streaming"} />
            )
          return (
            <PartView
              key={i}
              part={part}
              sessionId={view.sessionId}
              hideTrailing={view.status === "streaming" && i === lastTextIndex}
            />
          )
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
        <ToolsUsed
          calls={tools}
          streaming={view.status === "streaming"}
          open={toolsOpen}
          onOpenChange={setToolsOpen}
        />
        {(view.status === "complete" || view.status === "cancelled") && (
          <TurnActions view={view} isLast={isLast} />
        )}
      </MessageContent>
    </Message>
  )
}

/** A system event, e.g. a settled run, task or subagent resuming the chat.
 * Only the first line renders here, full logs live on the run page. The text
 * line drops whenever any ref part is present, since its chip already covers
 * it. */
function EventMessage({ view }: { view: TurnView }) {
  const textPart = view.parts.find((p) => p.type === "text")
  const firstLine = textPart?.text.split("\n")[0] ?? ""
  const runRefs = view.parts.filter((p) => p.type === "run-ref")
  const taskRefs = view.parts.filter((p) => p.type === "task-ref")
  const subagentRefs = view.parts.filter((p) => p.type === "subagent-ref")
  const subagentInputs = view.parts.filter((p) => p.type === "subagent-input")
  const showText =
    firstLine && runRefs.length === 0 && taskRefs.length === 0 && subagentRefs.length === 0

  return (
    <div className="mx-auto flex w-fit max-w-80p flex-col items-center gap-1.5 py-1 text-xs text-muted-foreground">
      {showText && <span>{firstLine}</span>}
      {runRefs.map((p, i) => (
        <RunChip key={`${p.run_id}-${i}`} runId={p.run_id} name={p.name} />
      ))}
      {taskRefs.map((p, i) => (
        <TaskChip key={`${p.task_id}-${i}`} part={p} />
      ))}
      {subagentRefs.map((p, i) => (
        <SubagentChip key={`${p.session_id}-${i}`} part={p} />
      ))}
      {subagentInputs.map((p, i) => (
        <div key={i} className="flex flex-col items-center gap-0.5">
          <FieldLines fields={p.input} />
        </div>
      ))}
    </div>
  )
}

/** Every tool call of the turn, in the order the agent made them; a nested
 * subagent's calls grouped under the call that dispatched it. A child-session
 * dispatch's summary points at the session it opened, and renders with the
 * subagent mark as a link instead of the ordinary foldable entry. */
function toolCalls(
  view: TurnView,
  activeProjectId: string | null,
  openSubagent: (projectId: string, sessionId: string) => void,
): ToolCallView[] {
  const calls: ToolCallView[] = []
  const byId = new Map<string, ToolCallView>()
  for (const p of view.parts) {
    if (p.type !== "tool-call") continue
    const dispatched = dispatchedAgent(p.name)
    const target = dispatchTarget(p.summary)
    const call: ToolCallView = {
      name: p.name,
      args: p.args,
      summary: p.summary,
      state: toolState(p.summary, view.status),
      ...(p.agent ? { agent: p.agent, agentLabel: subagentLabel(p.agent) } : {}),
      ...(dispatched ? { dispatches: subagentLabel(dispatched) } : {}),
      ...(target && activeProjectId
        ? { icon: Workflow, onOpen: () => openSubagent(activeProjectId, target) }
        : {}),
    }
    byId.set(p.id, call)
    const parent = p.parent_id ? byId.get(p.parent_id) : undefined
    if (parent) (parent.children ??= []).push(call)
    else calls.push(call)
  }
  return calls
}

interface Dispatch {
  agent: string
  label: string
  running: boolean
}

/** The subagents the outer agent dispatched, one per subagent in first-dispatch
 * order, running while any dispatch of it still is. */
function dispatches(calls: ToolCallView[]): Dispatch[] {
  const seen = new Map<string, Dispatch>()
  for (const call of calls) {
    const agent = dispatchedAgent(call.name)
    if (!agent) continue
    const entry = seen.get(agent) ?? { agent, label: subagentLabel(agent), running: false }
    entry.running ||= call.state === "running"
    seen.set(agent, entry)
  }
  return [...seen.values()]
}

/** `dispatched Scoper`, next to the Assistant label; a spinner while the
 * subagent runs. Clicking it unfolds the tool list below. */
function DispatchTag({ agent, label, running, onClick }: Dispatch & { onClick: () => void }) {
  return (
    <button
      type="button"
      data-slot="ai-dispatch-tag"
      data-agent={agent}
      data-state={running ? "running" : "done"}
      className="flex items-center gap-1 rounded-sm bg-muted px-1.5 text-2xs text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
      title={`The assistant dispatched the ${label} subagent. Show its calls.`}
      onClick={onClick}
    >
      {running ? <Spinner className="size-3 [&_svg]:size-3" /> : <Bot className="size-3" aria-hidden />}
      dispatched {label}
    </button>
  )
}

/** Per-turn footer with copy, token counts and time. Always shown on the last
 * turn, revealed on hover or focus for older ones. */
function TurnActions({ view, isLast }: { view: TurnView; isLast?: boolean }) {
  const text = partsText(view.parts)
  const { usage } = view
  const [copied, setCopied] = useState(false)
  const resetTimer = useRef<ReturnType<typeof setTimeout>>(undefined)
  useEffect(() => () => clearTimeout(resetTimer.current), [])

  const { deploymentMode } = useAuth()
  const showFeedback =
    view.role === "assistant" && view.status === "complete" && deploymentMode === "server"
  const empty = !text && !usage && !view.createdAt && !showFeedback

  const copy = async () => {
    if (await copyToClipboard(text)) {
      setCopied(true)
      clearTimeout(resetTimer.current)
      resetTimer.current = setTimeout(() => setCopied(false), 1500)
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
          variant="muted"
          size="icon-xs"
          onClick={copy}
        >
          {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
        </IconButton>
      )}
      {showFeedback && <TurnFeedback sessionId={view.sessionId} messageId={view.id} rating={view.rating} />}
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

/** Text, change cards and figures. Tool calls are grouped a level up. */
function PartView({
  part,
  sessionId,
  hideTrailing,
}: {
  part: Exclude<MessagePart, { type: "tool-call" }>
  sessionId: string
  /** While the turn is still streaming, hides a trailing fragment of the last text part
   * that could still turn into a reference chip once more tokens arrive. */
  hideTrailing?: boolean
}) {
  switch (part.type) {
    case "text":
      return <Response>{hideTrailing ? hideTrailingRef(part.text) : part.text}</Response>
    case "change-card":
      return <ChangeCard part={part} />
    case "figure":
      return <FigureView sessionId={sessionId} part={part} />
    case "plot":
    case "custom-figure":
      return <ChatChart part={part} />
    case "output":
      return <OutputCard envelope={parseEnvelope(part.envelope)} />
    default:
      return null
  }
}

/** A session figure a tool attached to the turn. A figure.json renders through `FigureCard`;
 * any other file renders in the same `ChartFrame` chrome a report chart gets, an image as an
 * `<img>`, anything else in a sandboxed iframe. A chat bubble
 * can render one too narrow to read, so a hover pill styled like `ChartPill` also links out to
 * the full-size figure and offers a download, both plain `IconButton`s since there is no
 * ECharts instance backing this to drive `ChartPill` itself. */
function FigureView({ sessionId, part }: { sessionId: string; part: FigurePart }) {
  if (part.media_type === "application/json") return <FigureCard sessionId={sessionId} part={part} />

  const src = `/api/v1/agent/sessions/${sessionId}/figures/${part.figure_id}`
  return (
    <div className="group/chart relative">
      <div
        className={cn(CHART_PILL_ROOT_CLASSES, CHART_PILL_HOVER_REVEAL_CLASSES)}
      >
        <IconButton
          label="Open"
          variant="ghost"
          size="icon-sm"
          className="rounded-full"
          render={<a href={src} target="_blank" rel="noreferrer" />}
        >
          <ExternalLink />
        </IconButton>
        <IconButton
          label="Download"
          variant="ghost"
          size="icon-sm"
          className="rounded-full"
          render={<a href={src} download />}
        >
          <Download />
        </IconButton>
      </div>
      <ChartFrame
        frame={{}}
        defaults={{ title: part.name, caption: part.caption }}
        selected={false}
        editable={false}
        onFrameChange={() => {}}
      >
        {part.media_type.startsWith("image/") ? (
          <img src={src} alt={part.name} className="max-w-full" />
        ) : (
          <iframe src={src} title={part.name} sandbox="allow-scripts" className="h-96 w-full" />
        )}
      </ChartFrame>
    </div>
  )
}

/** Empty summary means running while streaming, incomplete only if the turn stopped or failed. */
function toolState(summary: string, turnStatus: TurnView["status"]): ToolState {
  if (summary) return "done"
  if (turnStatus === "streaming") return "running"
  return turnStatus === "complete" ? "done" : "incomplete"
}
