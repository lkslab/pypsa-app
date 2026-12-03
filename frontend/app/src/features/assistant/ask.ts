import { createContext } from "react"
import type {
  AgentMessageResponse,
  AskPart,
  MessagePart,
  Question,
  QuestionAnswer,
} from "@/lib/api/types"

/** How a batch of question cards behaves in the thread. */
export type BatchState = "live" | "drawn" | "stale" | "answered"

/** The picks of the open batch by question id, seeded from defaults until the user touches one. */
export type Picks = Record<string, { values: string[]; touched: boolean }>

const askOf = (message: AgentMessageResponse): AskPart | undefined =>
  message.parts.parts?.find((p): p is AskPart => p.type === "ask")

const answerParts = (parts: MessagePart[] | undefined) =>
  (parts ?? []).flatMap((p) => (p.type === "answer" ? [p] : []))

const isOpen = (m: AgentMessageResponse) => m.status === "queued" || m.status === "streaming"

/** The state of each assistant message's batch, keyed by message id. Messages without an ask part get none. */
export function batchStates(messages: AgentMessageResponse[]): Map<string, BatchState> {
  const answered = new Set<string>()
  for (const m of messages) {
    if (m.role === "user") for (const a of answerParts(m.parts.parts)) answered.add(a.question_id)
  }
  const lastAssistant = messages.findLast((m) => m.role === "assistant")
  const anyOpen = messages.some((m) => m.role === "assistant" && isOpen(m))
  const states = new Map<string, BatchState>()
  for (const m of messages) {
    const ask = m.role === "assistant" ? askOf(m) : undefined
    if (!ask) continue
    if (ask.questions.some((q) => answered.has(q.id))) states.set(m.id, "answered")
    else if (isOpen(m)) states.set(m.id, "drawn")
    else if (m === lastAssistant && m.status === "complete" && !anyOpen) states.set(m.id, "live")
    else states.set(m.id, "stale")
  }
  return states
}

/** The live batch's message id and questions, whose picks are being collected. */
export function openBatch(
  messages: AgentMessageResponse[],
  states: Map<string, BatchState>,
): { id: string; questions: Question[] } | undefined {
  const m = messages.find((x) => states.get(x.id) === "live")
  const questions = m && askOf(m)?.questions
  return m && questions ? { id: m.id, questions } : undefined
}

/** Every asked question by id, for the compact cards to label what was answered. */
export function questionIndex(messages: AgentMessageResponse[]): Map<string, Question> {
  const index = new Map<string, Question>()
  for (const m of messages) {
    for (const q of (m.role === "assistant" ? askOf(m)?.questions : undefined) ?? []) {
      index.set(q.id, q)
    }
  }
  return index
}

/** The values the user answered each question with, by question id. */
export function answeredValues(messages: AgentMessageResponse[]): Map<string, string[]> {
  const values = new Map<string, string[]>()
  for (const m of messages) {
    if (m.role === "user")
      for (const a of answerParts(m.parts.parts)) values.set(a.question_id, a.values)
  }
  return values
}

/** A field value as the wire carries it. */
export const fieldValue = (name: string, value: number | string) => `${name}=${value}`

/** Defaults as picks, a choice's default options or a number whose fields all have one. */
export function seedPicks(questions: Question[]): Picks {
  const picks: Picks = {}
  for (const q of questions) {
    if (q.kind === "choice") {
      const defaults = q.options.filter((o) => o.default).map((o) => o.value)
      picks[q.id] = {
        values: q.multiple ? defaults : defaults.slice(0, 1),
        touched: false,
      }
    } else if (q.kind === "number") {
      const fields = q.fields ?? []
      const seeded =
        fields.length > 0 && fields.every((f) => f.default != null)
          ? fields.map((f) => fieldValue(f.name, f.default!))
          : []
      picks[q.id] = { values: seeded, touched: false }
    }
  }
  return picks
}

const hasText = (v: string) => v.trim() !== ""

/** Whether a pick answers its question: any non-empty value for a choice or text, a full field set for a number. */
export function isPicked(q: Question, pick: Picks[string] | undefined): boolean {
  const values = pick?.values ?? []
  if (q.kind === "number") {
    const wanted = (q.fields ?? []).length || 1
    return values.length === wanted
  }
  return values.some(hasText)
}

/** The offered answers of a question, the values a free string is told apart from. */
const offered = (q: Question): string[] =>
  q.kind === "choice" ? q.options.map((o) => o.value) : q.kind === "text" ? (q.readings ?? []) : []

/** The value that is not an offered one, what the free row shows. */
export function freeText(q: Question, values: string[]): string {
  const own = offered(q)
  return values.find((v) => !own.includes(v)) ?? ""
}

/** The values with the free string set, replacing the pick of a single choice or text and joining a multiple choice. */
export function withFreeText(q: Question, values: string[], text: string): string[] {
  if (q.kind === "choice" && q.multiple) {
    const own = offered(q)
    const kept = values.filter((v) => own.includes(v))
    return hasText(text) ? [...kept, text] : kept
  }
  return hasText(text) ? [text] : []
}

/** The picks as answers in batch order, `[]` for an unpicked question, with `ownOnly` keeping just the touched, picked ones. */
export function toAnswers(
  questions: Question[],
  picks: Picks,
  { ownOnly }: { ownOnly: boolean },
): QuestionAnswer[] {
  return questions.flatMap((q) => {
    const pick = picks[q.id]
    const picked = isPicked(q, pick)
    if (ownOnly && !(pick?.touched && picked)) return []
    const values = picked && pick ? pick.values.map((v) => v.trim()).filter(Boolean) : []
    return [{ question_id: q.id, values }]
  })
}

export interface AskContextValue {
  states: Map<string, BatchState>
  picks: Picks
  /** Answered values by question id. */
  answers: Map<string, string[]>
  questions: Map<string, Question>
  /** Whether the composer holds text, which lets a batch send with picks missing. */
  hasText: boolean
  setPick: (questionId: string, values: string[]) => void
  /** A send is in flight, so card buttons stay off against a double post. */
  busy: boolean
  /** `withText` carries the composer text along; only the batch footer does. */
  send: (answers: QuestionAnswer[], options?: { withText?: boolean }) => void
}

/** Inert until a pane provides one, as no batch is live. */
export const AskContext = createContext<AskContextValue>({
  states: new Map(),
  picks: {},
  answers: new Map(),
  questions: new Map(),
  hasText: false,
  busy: false,
  setPick: () => {},
  send: () => {},
})
