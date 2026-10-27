/**
 * The question card's pure helpers, apart from the components so the card
 * and the chat keep fast refresh: finding a reply's cards, a card's eyebrow
 * and the one line an answered card compacts to.
 */
import type { AnswerPart, MessagePart, QuestionPart } from "@/lib/api/client"

/** The question cards a reply carries, in order: one `ask_user` part per card of the turn's batch. */
export function questionsOf(parts: MessagePart[]): QuestionPart[] {
  return parts.filter((p): p is QuestionPart => p.type === "question")
}

/** `4 / 14 · sectors`, or the key alone outside the interview. */
export function eyebrow(part: Pick<QuestionPart, "key" | "position" | "total">): string {
  const key = part.key.replaceAll("_", " ")
  return part.position != null ? `${part.position} / ${part.total} · ${key}` : key
}

/** The answered card's one line: the chosen labels, a per-horizon list, or the typed note. */
export function answerLabel(part: QuestionPart, answer: AnswerPart): string {
  const values = answer.values ?? []
  if (values.length === 0) return "Answered in your own words below"
  const unit = part.unit ? ` ${part.unit}` : ""
  const labels = values.map((value) => {
    const option = (part.options ?? []).find((o) => o.value === value)
    if (option) return option.label
    const [name, number] = value.split("=")
    const field = number != null ? (part.fields ?? []).find((f) => f.name === name) : undefined
    return field ? `${field.label}: ${number}${unit}` : `${value}${unit}`
  })
  return labels.join(", ")
}
