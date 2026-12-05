import { format } from "date-fns"
import {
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
import { Message, MessageContent } from "./Message"
import { Response } from "./Response"
import { ThinkingLogo } from "./ThinkingLogo"
import { ToolsUsed, type ToolCallView, type ToolState } from "./ToolsUsed"
import { Button } from "@/components/ui/button"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { hideTrailingRef } from "@/components/references/remark-entity-refs"
import { IconButton } from "@/components/icon-button"
import { ReferenceChip } from "@/components/references/ReferenceChip"
import type { CostBlock, MessagePart, TokenUsage } from "@/lib/api/types"
import { copyToClipboard } from "@/lib/clipboard"
import { compactTokens } from "@/lib/format"
import { ChangeCard } from "./ChangeCard"
import { TurnFeedback } from "@/features/feedback"
import { useAuth } from "@/stores/auth"
import { openSettings } from "@/stores/dialogs"
import { useMoney } from "@/lib/use-money"
import { RunChip } from "@/features/runs"
import { ChartRefCard } from "./ChartRefCard"
import { ChatChart } from "./ChatChart"
import { CompactionMarker } from "./CompactionMarker"
import { CloneChip } from "./CloneChip"
import { partsText, type TurnView } from "./turn"
import { AnswerCards } from "./AnswerCards"
import { AskCards } from "./AskCards"

/** The token tooltip's text. Cached tokens only show once any were reused. */
function tokenTooltip(usage: TokenUsage, cost: number | null | undefined, money: Money): string {
  const input = usage.input_tokens ?? 0
  const output = usage.output_tokens ?? 0
  const cacheRead = usage.cache_read_tokens ?? 0
  const cached = cacheRead > 0 ? ` / ${compactTokens(cacheRead)} cached` : ""
  const spent = cost != null ? ` · ${money(cost)}` : ""
  return (
    `${compactTokens(input + output)} tokens ` +
    `(${compactTokens(input)} in / ${compactTokens(output)} out${cached})${spent}`
  )
}

type Money = (micros: number) => string

/** The session's running total, null when neither tokens nor cost are above zero. */
function sessionLine(totals: SessionTotals | undefined, money: Money): string | null {
  if (!totals) return null
  const parts = []
  if (totals.tokens) parts.push(`${compactTokens(totals.tokens)} tokens`)
  if (totals.cost.amount > 0) parts.push(money(totals.cost.amount))
  return parts.length ? `Session: ${parts.join(" · ")}` : null
}

/** The session's totals, which only the last row carries so the others stay memoized. */
export interface SessionTotals {
  tokens: number | null
  cost: CostBlock
}

/** Memoized, so ChatPane must keep `view` and the action callbacks identity-stable for unchanged messages. */
export const ChatMessage = memo(function ChatMessage({
  view,
  canRegenerate,
  onRegenerate,
  canSetVersion,
  onSetVersion,
  versionPending,
  isLast,
  sessionTotals,
}: {
  view: TurnView
  /** Passed to the last row only. */
  sessionTotals?: SessionTotals
  /** Offers another reply to the same prompt: the Retry button on a failed or
   * stopped reply, the Regenerate action on a completed one. */
  canRegenerate?: boolean
  onRegenerate?: (id: string) => void
  /** Offers the version arrows, which switch to the version at a 1-based index. */
  canSetVersion?: boolean
  onSetVersion?: (id: string, index: number) => void
  versionPending?: boolean
  isLast?: boolean
}) {
  if (view.role === "event") return <EventMessage view={view} />

  if (view.role === "user") {
    const text = partsText(view.parts)
    const answers = view.parts.flatMap((p) => (p.type === "answer" ? [p] : []))
    return (
      <Message from="user">
        <div className="group flex max-w-80p flex-col items-end gap-1">
          {answers.length > 0 && <AnswerCards answers={answers} hasText={text.trim() !== ""} />}
          {text && (
            <MessageContent className="max-w-full whitespace-pre-wrap">{text}</MessageContent>
          )}
          <TurnActions view={view} isLast={isLast} />
        </div>
      </Message>
    )
  }

  const tools = toolCalls(view)
  const lastTextIndex = view.parts.reduce((last, p, i) => (p.type === "text" ? i : last), -1)
  const thinking = view.status === "streaming" && !view.parts.some((p) => p.type !== "tool-call")

  return (
    <Message from="assistant">
      <MessageContent className="group flex flex-col gap-1">
        <div className="flex items-center gap-2">
          <ThinkingLogo thinking={thinking} />
        </div>
        {view.parts.map((part, i) => {
          if (part.type === "tool-call") return null
          return (
            <PartView
              key={i}
              part={part}
              messageId={view.id}
              hideTrailing={view.status === "streaming" && i === lastTextIndex}
            />
          )
        })}
        {view.parts.some((p) => p.type === "compaction") && <CompactionMarker />}
        {view.status === "cancelled" && (
          <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <CircleStop className="size-3.5" />
            Stopped
            {canRegenerate && (
              <Button variant="outline" size="xs" onClick={() => onRegenerate?.(view.id)}>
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
            {view.budgetRefusal ? (
              <Button variant="link" size="xs" onClick={() => openSettings("usage")}>
                View usage
              </Button>
            ) : (
              canRegenerate && (
                <Button variant="outline" size="xs" onClick={() => onRegenerate?.(view.id)}>
                  <RotateCw />
                  Retry
                </Button>
              )
            )}
          </div>
        )}
        {view.status === "interrupted" && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <Unplug className="size-3.5 shrink-0" />
            Interrupted by a server restart
            {canRegenerate && (
              <Button variant="outline" size="xs" onClick={() => onRegenerate?.(view.id)}>
                <RotateCw />
                Retry
              </Button>
            )}
          </div>
        )}
        <ToolsUsed calls={tools} streaming={view.status === "streaming"} />
        {(view.status === "complete" || view.status === "cancelled") && (
          <TurnActions
            view={view}
            isLast={isLast}
            sessionTotals={sessionTotals}
            canRegenerate={canRegenerate}
            onRegenerate={onRegenerate}
            canSetVersion={canSetVersion}
            onSetVersion={onSetVersion}
            versionPending={versionPending}
          />
        )}
      </MessageContent>
    </Message>
  )
})

/** A system event, e.g. a settled run or clone resuming the chat.
 * Only the first line renders here, full logs live on the run page. The text
 * line drops whenever any ref part is present, since its chip already covers
 * it. */
function EventMessage({ view }: { view: TurnView }) {
  const textPart = view.parts.find((p) => p.type === "text")
  const firstLine = textPart?.text.split("\n")[0] ?? ""
  const runRefs = view.parts.filter((p) => p.type === "run-ref")
  const cloneRefs = view.parts.filter((p) => p.type === "clone-ref")
  const showText = firstLine && runRefs.length === 0 && cloneRefs.length === 0

  return (
    <div className="mx-auto flex w-fit max-w-80p flex-col items-center gap-1.5 py-1 text-xs text-muted-foreground">
      {showText && <span>{firstLine}</span>}
      {runRefs.map((p, i) => (
        <RunChip key={`${p.run_id}-${i}`} runId={p.run_id} name={p.name} />
      ))}
      {cloneRefs.map((p, i) => (
        <CloneChip key={`${p.project_id}-${i}`} part={p} />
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
    const call: ToolCallView = {
      name: p.name,
      args: p.args,
      summary: p.summary,
      state: toolState(p.summary, view.status),
      ...(p.agent ? { agent: p.agent } : {}),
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

/** Per-turn footer with copy, token counts and time. Always shown on the last
 * turn, revealed on hover or focus for older ones. */
function TurnActions({
  view,
  isLast,
  sessionTotals,
  canRegenerate,
  onRegenerate,
  canSetVersion,
  onSetVersion,
  versionPending,
}: {
  view: TurnView
  isLast?: boolean
  sessionTotals?: SessionTotals
  canRegenerate?: boolean
  onRegenerate?: (id: string) => void
  canSetVersion?: boolean
  onSetVersion?: (id: string, index: number) => void
  versionPending?: boolean
}) {
  const text = partsText(view.parts)
  const { usage } = view
  const money = useMoney()
  const [copied, setCopied] = useState(false)
  const resetTimer = useRef<ReturnType<typeof setTimeout>>(undefined)
  useEffect(() => () => clearTimeout(resetTimer.current), [])

  const { feedbackInbox } = useAuth()
  const showFeedback = view.role === "assistant" && view.status === "complete" && feedbackInbox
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
        isLast
          ? ""
          : "opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100"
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
      {view.status === "complete" && canRegenerate && (
        <IconButton
          label="Regenerate"
          type="button"
          variant="muted"
          size="icon-xs"
          onClick={() => onRegenerate?.(view.id)}
        >
          <RotateCw className="size-3.5" />
        </IconButton>
      )}
      {canSetVersion && view.versionIndex != null && view.versionCount != null && (
        <div className="flex items-center gap-0.5">
          <IconButton
            label="Previous version"
            type="button"
            variant="muted"
            size="icon-xs"
            disabled={versionPending || view.versionIndex <= 1}
            onClick={() => onSetVersion?.(view.id, (view.versionIndex ?? 1) - 1)}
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
            onClick={() => onSetVersion?.(view.id, (view.versionIndex ?? 0) + 1)}
          >
            <ChevronRight className="size-3.5" />
          </IconButton>
        </div>
      )}
      {showFeedback && (
        <TurnFeedback sessionId={view.sessionId} messageId={view.id} rating={view.rating} />
      )}
      {usage && isLast && (
        <Tooltip>
          <TooltipTrigger
            render={<span aria-label="Token usage" />}
            className="text-muted-foreground transition-colors hover:text-foreground"
          >
            <Info className="size-3.5" />
          </TooltipTrigger>
          <TooltipContent>
            <div>{tokenTooltip(usage, view.cost, money)}</div>
            {sessionLine(sessionTotals, money) && <div>{sessionLine(sessionTotals, money)}</div>}
          </TooltipContent>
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
  messageId,
  hideTrailing,
}: {
  part: Exclude<MessagePart, { type: "tool-call" }>
  messageId: string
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
    case "ask":
      return <AskCards messageId={messageId} questions={part.questions} />
    case "answer":
      // Only a user row carries one, and its own branch renders it as compact cards.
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
