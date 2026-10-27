import { format } from "date-fns"
import {
  Bot,
  Check,
  ChevronLeft,
  ChevronRight,
  CircleStop,
  Copy,
  Info,
  RotateCw,
  TriangleAlert,
  Unplug,
} from "lucide-react"
import { memo, useEffect, useRef, useState } from "react"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { Message, MessageContent } from "./ai-elements/message"
import { Response } from "./ai-elements/response"
import { ThinkingLogo } from "./ai-elements/thinking-logo"
import { ToolsUsed, type ToolCallView, type ToolState } from "./ai-elements/tool"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { hideTrailingRef } from "@/components/references/remark-entity-refs"
import { IconButton } from "@/components/icon-button"
import { ReferenceChip } from "@/components/references/ReferenceChip"
import type { AnswerPart, MessagePart, TokenUsage } from "@/lib/api/client"
import { copyToClipboard } from "@/lib/clipboard"
import { compactTokens } from "@/lib/format"
import { ChangeCard } from "@/features/changes"
import { TurnFeedback } from "@/features/feedback"
import { useAuth } from "@/stores/auth"
import { RunChip } from "@/features/runs"
import { ChatChart } from "./ChatChart"
import { ChartRefCard } from "./ChartRefCard"
import { dispatchedAgent, subagentLabel } from "./context"
import { CompactionMarker } from "./CompactionMarker"
import { QuestionBatchFooter, QuestionCard, type QuestionBatch, type QuestionCardActions, type QuestionCardState } from "./QuestionCard"
import { TaskChip } from "./TaskChip"
import { partsText, type TurnView } from "./turn"

/** Labels for the `skill` parts older transcripts carry (user-invoked skills, gone since the composer lost its buttons). */
const SKILL_LABELS: Record<string, string> = { study: "Study", playground: "Playground" }

/** The token tooltip's text. Cached tokens only show once any were reused. */
function tokenTooltip(usage: TokenUsage): string {
  const cached =
    usage.cache_read_tokens > 0 ? ` / ${compactTokens(usage.cache_read_tokens)} cached` : ""
  return (
    `${compactTokens(usage.input_tokens + usage.output_tokens)} tokens ` +
    `(${compactTokens(usage.input_tokens)} in / ${compactTokens(usage.output_tokens)} out${cached})`
  )
}

/** Memoized, so ChatPane must keep `view`/`onRegenerate` identities stable for unchanged messages. */
export const ChatMessage = memo(function ChatMessage({
  view,
  onRegenerate,
  onSetVersion,
  versionPending,
  isLast,
  answers,
  questionActions,
  picks,
  batch,
}: {
  view: TurnView
  /** Another reply to the same prompt: the Retry button on a failed or stopped
   * reply, the Regenerate action on a completed one. Last reply only. */
  onRegenerate?: () => void
  /** Switches the last reply to the version at this 1-based index. */
  onSetVersion?: (index: number) => void
  versionPending?: boolean
  isLast?: boolean
  /** The user's answers to question cards, by card id, from the messages that
   * followed them: each card compacts to its own. */
  answers?: ReadonlyMap<string, AnswerPart>
  /** Set on the last reply while its cards can still be answered: each card's actions, by id. */
  questionActions?: ReadonlyMap<string, QuestionCardActions>
  /** In a batch, the values picked on each card so far, by id. */
  picks?: Record<string, string[]>
  /** Set on the last reply when two or more of its cards wait: the batch's footer. */
  batch?: QuestionBatch
}) {
  if (view.role === "event") return <EventMessage view={view} />

  if (view.role === "user") {
    const text = partsText(view.parts)
    const skills = view.parts.flatMap((p) => (p.type === "skill" ? [p.name] : []))
    // An answer chosen on a card is shown by the card itself, compacted, so
    // the row repeats nothing; a typed answer still shows as the bubble.
    if (!text && view.parts.some((p) => p.type === "answer")) return null
    return (
      <Message from="user">
        <div className="group flex max-w-80p flex-col items-end gap-1">
          {skills.map((name) => (
            <Badge key={name} variant="secondary">
              /{name}
              <span className="text-muted-foreground">{SKILL_LABELS[name] ?? name}</span>
            </Badge>
          ))}
          {text && <MessageContent className="max-w-full whitespace-pre-wrap">{text}</MessageContent>}
          <TurnActions view={view} isLast={isLast} />
        </div>
      </Message>
    )
  }

  return (
    <AssistantMessage
      view={view}
      onRegenerate={onRegenerate}
      onSetVersion={onSetVersion}
      versionPending={versionPending}
      isLast={isLast}
      answers={answers}
      questionActions={questionActions}
      picks={picks}
      batch={batch}
    />
  )
})

/** How a reply's card draws: answered once the next message answered it,
 * live while it is the last reply and its turn is complete, pending while
 * that turn still streams, stale once the conversation moved on past it. */
function questionState(view: TurnView, isLast: boolean | undefined, answer: AnswerPart | undefined, live: boolean): QuestionCardState {
  if (answer) return "answered"
  if (live) return "live"
  if (isLast && view.status === "streaming") return "pending"
  return isLast ? "pending" : "stale"
}

/** An assistant turn: its parts, then the tools it used, folded. The header
 * names every subagent the turn dispatched in-process; a tag unfolds the tool
 * list, where the dispatch and the subagent's own calls sit. */
function AssistantMessage({
  view,
  onRegenerate,
  onSetVersion,
  versionPending,
  isLast,
  answers,
  questionActions,
  picks,
  batch,
}: {
  view: TurnView
  onRegenerate?: () => void
  onSetVersion?: (index: number) => void
  versionPending?: boolean
  isLast?: boolean
  answers?: ReadonlyMap<string, AnswerPart>
  questionActions?: ReadonlyMap<string, QuestionCardActions>
  picks?: Record<string, string[]>
  batch?: QuestionBatch
}) {
  const [toolsOpen, setToolsOpen] = useState(false)
  const tools = toolCalls(view)
  const lastTextIndex = view.parts.reduce((last, p, i) => (p.type === "text" ? i : last), -1)
  const thinking = view.status === "streaming" && !view.parts.some((p) => p.type !== "tool-call")
  const cardsLive = questionActions !== undefined && view.status === "complete"

  return (
    <Message from="assistant">
      <MessageContent className="group flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <ThinkingLogo thinking={thinking} />
          {dispatches(tools).map((d) => (
            <DispatchTag key={d.agent} {...d} onClick={() => setToolsOpen(true)} />
          ))}
        </div>
        {view.parts.map((part, i) => {
          if (part.type === "tool-call") return null
          if (part.type === "question") {
            const answer = answers?.get(part.id)
            const cardState = questionState(view, isLast, answer, cardsLive)
            return (
              <QuestionCard
                key={part.id}
                part={part}
                state={cardState}
                answer={answer}
                actions={cardState === "live" ? questionActions?.get(part.id) : undefined}
                picked={picks?.[part.id]}
                batch={batch !== undefined}
              />
            )
          }
          return (
            <PartView
              key={i}
              part={part}
              hideTrailing={view.status === "streaming" && i === lastTextIndex}
            />
          )
        })}
        {batch && cardsLive && <QuestionBatchFooter batch={batch} />}
        {view.parts.some((p) => p.type === "compaction") && <CompactionMarker />}
        {view.status === "cancelled" && (
          <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <CircleStop className="size-3.5" />
            Stopped
            {onRegenerate && (
              <Button variant="outline" size="xs" onClick={onRegenerate}>
                <RotateCw />
                Retry
              </Button>
            )}
          </div>
        )}
        {view.status === "error" && (
          <div className="flex items-center gap-2 text-xs text-destructive">
            <TriangleAlert className="size-3.5 shrink-0" />
            {view.error ?? "Something went wrong"}
            {view.configError && (
              <ModelSettingsHint
                link="Check model settings"
                ask="Ask an admin to check the assistant's model settings"
                variant="button"
                className="shrink-0"
              />
            )}
            {onRegenerate && (
              <Button variant="outline" size="xs" onClick={onRegenerate}>
                <RotateCw />
                Retry
              </Button>
            )}
          </div>
        )}
        {view.status === "interrupted" && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <Unplug className="size-3.5 shrink-0" />
            Interrupted before it finished
            {onRegenerate && (
              <Button variant="outline" size="xs" onClick={onRegenerate}>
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
          <TurnActions
            view={view}
            isLast={isLast}
            onRegenerate={onRegenerate}
            onSetVersion={onSetVersion}
            versionPending={versionPending}
          />
        )}
      </MessageContent>
    </Message>
  )
}

/** A system event, e.g. a settled run or task resuming the chat.
 * Only the first line renders here, full logs live on the run page. The text
 * line drops whenever any ref part is present, since its chip already covers
 * it. */
function EventMessage({ view }: { view: TurnView }) {
  const textPart = view.parts.find((p) => p.type === "text")
  const firstLine = textPart?.text.split("\n")[0] ?? ""
  const runRefs = view.parts.filter((p) => p.type === "run-ref")
  const taskRefs = view.parts.filter((p) => p.type === "task-ref")
  const showText = firstLine && runRefs.length === 0 && taskRefs.length === 0

  return (
    <div className="mx-auto flex w-fit max-w-80p flex-col items-center gap-1.5 py-1 text-xs text-muted-foreground">
      {showText && <span>{firstLine}</span>}
      {runRefs.map((p, i) => (
        <RunChip key={`${p.run_id}-${i}`} runId={p.run_id} name={p.name} />
      ))}
      {taskRefs.map((p, i) => (
        <TaskChip key={`${p.task_id}-${i}`} part={p} />
      ))}
    </div>
  )
}

/** Every tool call of the turn, in the order the agent made them. A call a
 * subagent made nests under the earlier call whose id is its `parent_id`, one
 * level deep; one whose parent is missing, or is itself a nested child, stays
 * at the top level (deliberately one level deep). */
function toolCalls(view: TurnView): ToolCallView[] {
  const top: ToolCallView[] = []
  const byId = new Map<string, ToolCallView>()
  for (const p of view.parts) {
    if (p.type !== "tool-call") continue
    const dispatched = dispatchedAgent(p.name)
    const call: ToolCallView = {
      name: p.name,
      args: p.args,
      summary: p.summary,
      state: toolState(p.summary, view.status),
      ...(p.agent ? { agent: p.agent, agentLabel: subagentLabel(p.agent) } : {}),
      ...(dispatched ? { dispatches: subagentLabel(dispatched) } : {}),
    }
    const parent = p.parent_id ? byId.get(p.parent_id) : undefined
    if (parent) {
      parent.children = [...(parent.children ?? []), call]
    } else {
      top.push(call)
      byId.set(p.id, call)
    }
  }
  return top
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
function TurnActions({
  view,
  isLast,
  onRegenerate,
  onSetVersion,
  versionPending,
}: {
  view: TurnView
  isLast?: boolean
  onRegenerate?: () => void
  onSetVersion?: (index: number) => void
  versionPending?: boolean
}) {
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
      {view.status === "complete" && onRegenerate && (
        <IconButton label="Regenerate" type="button" variant="muted" size="icon-xs" onClick={onRegenerate}>
          <RotateCw className="size-3.5" />
        </IconButton>
      )}
      {onSetVersion && view.versionIndex != null && view.versionCount != null && (
        <div className="flex items-center gap-0.5">
          <IconButton
            label="Previous version"
            type="button"
            variant="muted"
            size="icon-xs"
            disabled={versionPending || view.versionIndex <= 1}
            onClick={() => onSetVersion((view.versionIndex ?? 1) - 1)}
          >
            <ChevronLeft className="size-3.5" />
          </IconButton>
          <span className="text-2xs text-muted-foreground tabular-nums">
            {view.versionIndex}/{view.versionCount}
          </span>
          <IconButton
            label="Next version"
            type="button"
            variant="muted"
            size="icon-xs"
            disabled={versionPending || view.versionIndex >= view.versionCount}
            onClick={() => onSetVersion((view.versionIndex ?? 0) + 1)}
          >
            <ChevronRight className="size-3.5" />
          </IconButton>
        </div>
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

/** Text, change cards, reports and charts. Tool calls are grouped a level up. */
function PartView({
  part,
  hideTrailing,
}: {
  part: Exclude<MessagePart, { type: "tool-call" | "question" }>
  /** While the turn is still streaming, hides a trailing fragment of the last text part
   * that could still turn into a reference chip once more tokens arrive. */
  hideTrailing?: boolean
}) {
  switch (part.type) {
    case "text":
      return <Response>{hideTrailing ? hideTrailingRef(part.text) : part.text}</Response>
    case "change-card":
      return <ChangeCard part={part} />
    case "report-ref":
      return (
        <div>
          <ReferenceChip kind="report" id={part.report_id} />
        </div>
      )
    case "chart":
      return <ChatChart part={part} />
    case "chart-ref":
      return <ChartRefCard part={part} />
    case "compaction":
      // Rendered once after all other parts, see ChatMessage.
      return null
    case "skill":
      // Only a user row carries one, and its own branch renders it as a chip.
      return null
    case "answer":
      // A user row's reply to a card: the card compacts to it, the row shows its text alone.
      return null
    default:
      return null
  }
}

/** Empty summary means running while streaming, incomplete only if the turn stopped or failed. */
function toolState(summary: string, turnStatus: TurnView["status"]): ToolState {
  if (summary) return "done"
  if (turnStatus === "streaming") return "running"
  return turnStatus === "complete" ? "done" : "incomplete"
}
