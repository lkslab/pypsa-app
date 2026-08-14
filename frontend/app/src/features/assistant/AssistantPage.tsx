import { MessageSquarePlus, Send, Sparkles, Trash2 } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import { useNavigate, useParams } from "react-router"
import { Denied } from "@/components/Denied"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { renderMarkdown } from "@/features/reports/markdown"
import type { AgentMessageParts, AgentMessageResponse } from "@/lib/api/client"
import { useAgentTurn } from "@/lib/api/agent-stream"
import {
  useAgentMessages,
  useAgentSessions,
  useCreateAgentSession,
  useDeleteAgentSession,
  useSendAgentMessage,
} from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { cn } from "@/lib/utils"

type MessagePart = NonNullable<AgentMessageParts["parts"]>[number]
type TextPart = Extract<MessagePart, { type: "text" }>
type ToolCallPart = Extract<MessagePart, { type: "tool-call" }>
type ReportRefPart = Extract<MessagePart, { type: "report-ref" }>

const isTextPart = (part: MessagePart): part is TextPart => part.type === "text"
const isToolCallPart = (part: MessagePart): part is ToolCallPart => part.type === "tool-call"
const isReportRefPart = (part: MessagePart): part is ReportRefPart => part.type === "report-ref"

/** The assistant chat. Sessions on the left rail, one conversation on the right. */
export default function AssistantPage() {
  const { agentEnabled, mode } = useAuth()
  const { sessionId } = useParams()

  if (mode === "loading") return null
  if (!agentEnabled) return <Denied>The assistant is not enabled on this server.</Denied>

  return (
    <div className="flex h-full">
      <SessionRail activeId={sessionId} />
      {sessionId ? <ChatPane key={sessionId} sessionId={sessionId} /> : <EmptyState />}
    </div>
  )
}

function SessionRail({ activeId }: { activeId?: string }) {
  const navigate = useNavigate()
  const { data: sessions } = useAgentSessions()
  const createSession = useCreateAgentSession()
  const deleteSession = useDeleteAgentSession()

  return (
    <div className="flex w-64 shrink-0 flex-col border-r bg-sidebar">
      <div className="flex items-center justify-between border-b px-3 py-2.5">
        <span className="text-[13px] font-semibold">Assistant</span>
        <Button
          variant="ghost"
          size="icon"
          className="size-7"
          onClick={() => createSession.mutate(undefined)}
          disabled={createSession.isPending}
        >
          <MessageSquarePlus className="size-4" />
        </Button>
      </div>
      <div className="flex-1 overflow-y-auto p-1">
        {(sessions ?? []).map((s) => (
          <div
            key={s.id}
            className={cn(
              "group flex h-8 cursor-pointer items-center gap-2 rounded-md px-2 text-[13px] hover:bg-list-item-hover",
              s.id === activeId && "bg-list-item-hover",
            )}
            onClick={() => navigate(`/assistant/${s.id}`)}
          >
            <span className="min-w-0 flex-1 truncate">{s.name}</span>
            <Button
              variant="ghost"
              size="icon"
              className="size-6 opacity-0 group-hover:opacity-100"
              onClick={(e) => {
                e.stopPropagation()
                deleteSession.mutate(s.id)
                if (s.id === activeId) navigate("/assistant")
              }}
            >
              <Trash2 className="size-3.5" />
            </Button>
          </div>
        ))}
      </div>
    </div>
  )
}

function EmptyState() {
  const createSession = useCreateAgentSession()
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-3 text-muted-foreground">
      <Sparkles className="size-8" />
      <p className="text-sm">Ask about your networks, or have a report written.</p>
      <Button onClick={() => createSession.mutate(undefined)}>New session</Button>
    </div>
  )
}

function ChatPane({ sessionId }: { sessionId: string }) {
  const { data: messages, refetch } = useAgentMessages(sessionId)
  const send = useSendAgentMessage(sessionId)
  const [liveMessageId, setLiveMessageId] = useState<string | null>(null)
  const turn = useAgentTurn(sessionId, liveMessageId)
  const [input, setInput] = useState("")
  const bottomRef = useRef<HTMLDivElement>(null)
  // Ids the client has already seen through to done/error. A message can stay
  // "streaming" in a stale refetch (e.g. an orphaned turn the server hasn't
  // healed yet), so without this the resume effect below would re-arm the same
  // id forever — a new EventSource on every render, no way out.
  const finishedRef = useRef<Set<string>>(new Set())

  // A streaming message may already exist after a reload, resume its stream —
  // unless this client already ran that id to a terminal state this session.
  useEffect(() => {
    const streaming = messages?.find(
      (m) => m.status === "streaming" && !finishedRef.current.has(m.id),
    )
    if (streaming && !liveMessageId) setLiveMessageId(streaming.id)
  }, [messages, liveMessageId])

  useEffect(() => {
    if (turn.status === "done" || turn.status === "error") {
      if (liveMessageId) finishedRef.current.add(liveMessageId)
      refetch().then(() => setLiveMessageId(null))
    }
  }, [turn.status, refetch, liveMessageId])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" })
  }, [messages, turn.text])

  const busy = send.isPending || turn.status === "streaming"

  const submit = () => {
    const content = input.trim()
    if (!content || busy) return
    setInput("")
    send.mutate(content, { onSuccess: (r) => setLiveMessageId(r.message_id) })
  }

  return (
    <div className="flex min-w-0 flex-1 flex-col">
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-3xl flex-col gap-3 px-6 py-6">
          {(messages ?? [])
            .filter((m) => m.id !== liveMessageId)
            .map((m) => (
              <MessageBubble key={m.id} message={m} />
            ))}
          {liveMessageId && <LiveBubble turn={turn} />}
          <div ref={bottomRef} />
        </div>
      </div>
      <div className="border-t p-3">
        <div className="mx-auto flex max-w-3xl items-end gap-2">
          <Textarea
            rows={1}
            placeholder="Ask about your networks…"
            className="max-h-32 min-h-9 resize-none"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault()
                submit()
              }
            }}
          />
          <Button size="icon" className="size-9 shrink-0" onClick={submit} disabled={busy}>
            {busy ? <Spinner className="size-4" /> : <Send className="size-4" />}
          </Button>
        </div>
      </div>
    </div>
  )
}

function ToolRow({ name, summary }: { name: string; summary?: string }) {
  return (
    <div className="rounded-md border bg-surface-low px-2 py-1 text-xs text-muted-foreground">
      ran <span className="font-mono">{name}</span>
      {summary ? <span className="opacity-70"> · {summary}</span> : null}
    </div>
  )
}

function ReportChip({ reportId, name }: { reportId: string; name: string }) {
  const navigate = useNavigate()
  return (
    <button
      type="button"
      className="w-fit rounded-md border bg-card px-2 py-1 text-xs hover:bg-list-item-hover"
      onClick={() => navigate(`/reports/${reportId}`)}
    >
      Report created: <span className="font-medium">{name}</span>
    </button>
  )
}

function MessageBubble({ message }: { message: AgentMessageResponse }) {
  const parts = message.parts.parts ?? []
  if (message.role === "user") {
    const text = parts.filter(isTextPart).map((p) => p.text).join("")
    return (
      <div className="max-w-[85%] self-end whitespace-pre-wrap rounded-lg bg-primary px-3 py-2 text-sm text-primary-foreground">
        {text}
      </div>
    )
  }
  return (
    <div className="flex max-w-[85%] flex-col gap-2 self-start">
      {parts.map((part, i) => {
        if (isTextPart(part))
          return (
            <div key={i} className="space-y-3 rounded-lg border bg-card px-3 py-2 text-sm leading-relaxed">
              {renderMarkdown(part.text)}
            </div>
          )
        if (isToolCallPart(part)) return <ToolRow key={i} name={part.name} summary={part.summary} />
        if (isReportRefPart(part)) return <ReportChip key={i} reportId={part.report_id} name={part.name} />
        return null
      })}
      {message.status === "error" && (
        <div className="rounded-md border border-destructive/40 px-2 py-1 text-xs text-destructive">
          This turn failed. Send a new message to retry.
        </div>
      )}
    </div>
  )
}

function LiveBubble({ turn }: { turn: ReturnType<typeof useAgentTurn> }) {
  return (
    <div className="flex max-w-[85%] flex-col gap-2 self-start">
      {turn.tools.map((t) => (
        <ToolRow key={t.id} name={t.name} summary={t.summary} />
      ))}
      {turn.reports.map((r) => (
        <ReportChip key={r.report_id} reportId={r.report_id} name={r.name} />
      ))}
      <div className="space-y-3 rounded-lg border bg-card px-3 py-2 text-sm leading-relaxed">
        {turn.text ? renderMarkdown(turn.text) : <Spinner className="size-4" />}
      </div>
      {turn.error && (
        <div className="rounded-md border border-destructive/40 px-2 py-1 text-xs text-destructive">
          {turn.error}
        </div>
      )}
    </div>
  )
}
