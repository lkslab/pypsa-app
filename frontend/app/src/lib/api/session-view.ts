/** The session view's pure state: the two log cursors, the frame reducer, the newest-wins merge and tool-touched query keys. */
import { replaceEqualDeep } from "@tanstack/react-query"
import type { AgentMessageResponse, AgentSessionView, Resource, WireFrame } from "./client"
import { keys } from "./queries/keys"

type Message = AgentMessageResponse
type Parts = NonNullable<Message["parts"]["parts"]>

/** The sort key of a log id `"<ms>-<seq>"`; a bare `"0"` reads as `[0, 0]`. Compared as numbers, never as strings. */
export function logOrder(id: string): [number, number] {
  const [first, second = "0"] = id.split("-", 2)
  return [Number(first), Number(second)]
}

export function isAfter(id: string, cursor: string): boolean {
  const [ms, seq] = logOrder(id)
  const [cursorMs, cursorSeq] = logOrder(cursor)
  return ms === cursorMs ? seq > cursorSeq : ms > cursorMs
}

/**
 * The view after one frame with log id `id`. A live frame (`text-delta`, `part`, `tool-result`) is
 * gated by its row's `parts_seq` alone, since the server publishes a batch before it commits the row
 * and a view read in between carries a `seq` past parts its row lacks; every other frame is gated
 * by `view.seq`. `seq` only moves forwards, and a frame that changes nothing returns the same object.
 */
export function apply(view: AgentSessionView, frame: WireFrame, id: string): AgentSessionView {
  const live = frame.event === "text-delta" || frame.event === "part" || frame.event === "tool-result"
  if (!live && !isAfter(id, view.seq)) return view
  const next = reduce(view, frame, id)
  return isAfter(id, view.seq) ? { ...next, seq: id } : next
}

function reduce(view: AgentSessionView, frame: WireFrame, id: string): AgentSessionView {
  switch (frame.event) {
    case "text-delta":
      return patchParts(view, frame.message_id, id, (parts) => {
        const last = parts.at(-1)
        return last?.type === "text"
          ? [...parts.slice(0, -1), { ...last, text: last.text + frame.delta }]
          : [...parts, { type: "text", text: frame.delta }]
      })
    case "part":
      return patchParts(view, frame.message_id, id, (parts) => {
        const next = [...parts]
        if (frame.index < next.length) next[frame.index] = frame.part
        else next.push(frame.part)
        return next
      })
    case "tool-result":
      return patchParts(view, frame.message_id, id, (parts) =>
        parts.map((part) =>
          part.type === "tool-call" && part.id === frame.id ? { ...part, summary: frame.summary } : part,
        ),
      )
    case "message":
      return upsert(view, frame.message, id)
    case "monitors":
      return { ...view, monitors: frame.monitors }
    case "session":
      return {
        ...view,
        name: frame.name,
        model: frame.model,
        skills: frame.skills,
        invoked_skills: frame.invoked_skills,
        report_id: frame.report_id,
      }
    case "project":
      return view
  }
}

/** Rewrites one message's parts when the frame is after its `parts_seq`; every other row keeps identity. */
function patchParts(
  view: AgentSessionView,
  messageId: string,
  id: string,
  update: (parts: Parts) => Parts,
): AgentSessionView {
  const messages = view.messages ?? []
  const index = messages.findIndex((m) => m.id === messageId)
  const row = messages[index]
  if (!row || !isAfter(id, row.parts_seq)) return view
  const next = [...messages]
  next[index] = { ...row, parts: { ...row.parts, parts: update(row.parts.parts ?? []) }, parts_seq: id }
  return { ...view, messages: next }
}

/**
 * A `message` frame removes, replaces or appends a row, and an assistant row replaces the shown reply to the same prompt.
 * The row's `parts_seq` becomes the frame id and the previous copy's rating survives.
 */
function upsert(view: AgentSessionView, message: Message, id: string): AgentSessionView {
  const messages = view.messages ?? []
  if (!message.active) {
    const kept = messages.filter((m) => m.id !== message.id)
    return kept.length === messages.length ? view : { ...view, messages: kept }
  }
  const same = messages.findIndex((m) => m.id === message.id)
  const previous = messages[same]
  const index =
    same >= 0 || message.role !== "assistant" || message.prompt_id == null
      ? same
      : messages.findIndex((m) => m.role === "assistant" && m.prompt_id === message.prompt_id)
  const row: Message = { ...message, rating: previous?.rating ?? message.rating, parts_seq: id }
  const next = [...messages]
  if (index < 0) next.push(row)
  else next[index] = row
  return { ...view, messages: next }
}

/**
 * Newest wins: the later `seq` supplies the session fields and row order, each row comes from the
 * greater `parts_seq`, and `rating` is `fresh`'s. Ties go to `fresh`, unchanged rows keep `old`'s identity.
 */
export function merge(old: AgentSessionView | undefined, fresh: AgentSessionView): AgentSessionView {
  if (!old) return fresh
  const newer = isAfter(old.seq, fresh.seq) ? old : fresh
  const oldRows = new Map((old.messages ?? []).map((m) => [m.id, m]))
  const freshRows = new Map((fresh.messages ?? []).map((m) => [m.id, m]))
  const messages = (newer.messages ?? []).map((member) => {
    const o = oldRows.get(member.id)
    const f = freshRows.get(member.id)
    const winner = o && f ? (isAfter(o.parts_seq, f.parts_seq) ? o : f) : (o ?? f)!
    return f && f.rating !== winner.rating ? { ...winner, rating: f.rating } : winner
  })
  return replaceEqualDeep(old, { ...newer, messages })
}

export interface ToolEffectContext {
  sessionId: string
  projectId?: string
  boundReportId?: string | null
}

export type QueryKeys = readonly (readonly unknown[])[]

/** The query keys each touched resource stales, given the turn's session, project and bound report. */
const resourceKeys = {
  runs: () => [keys.runs(), keys.adminRuns()],
  session: (ctx) => [keys.agentSession(ctx.sessionId)],
  "project-contents": (ctx) => (ctx.projectId ? [keys.projectContents(ctx.projectId)] : []),
  workflow: (ctx) => (ctx.projectId ? [keys.workflowStatus(ctx.projectId)] : []),
  workdir: (ctx) => (ctx.projectId ? [keys.projectWorkdirRoot(ctx.projectId)] : []),
  networks: (ctx) => (ctx.projectId ? [keys.projectNetworks(ctx.projectId)] : []),
  reports: (ctx) => [ctx.boundReportId ? keys.report(ctx.boundReportId) : keys.reportRoot(), keys.reports()],
} satisfies Record<Resource, (ctx: ToolEffectContext) => QueryKeys>

/** The union of each touched resource's keys, deduplicated by key identity. */
export function effectKeys(touched: readonly Resource[], ctx: ToolEffectContext): QueryKeys {
  const seen = new Set<string>()
  const out: (readonly unknown[])[] = []
  for (const resource of touched) {
    for (const key of resourceKeys[resource](ctx)) {
      const id = JSON.stringify(key)
      if (seen.has(id)) continue
      seen.add(id)
      out.push(key)
    }
  }
  return out
}
