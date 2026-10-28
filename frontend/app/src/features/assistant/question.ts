/**
 * The question card's pure helpers, apart from the components so the card
 * and the chat keep fast refresh: finding a reply's cards, a card's eyebrow,
 * what a card shows chosen before anyone touches it, and the one line an
 * answered card compacts to.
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

/** A number the way a card shows it: whole, or rounded to two decimals. */
export function formatNumber(value: number): string {
  return Number.isInteger(value) ? String(value) : String(Math.round(value * 100) / 100)
}

/** What a card shows chosen before anyone touches it, the pick it starts a
 * batch with: a single's default row, a multi's default rows, a number's
 * default preset (the first, failing a tagged one) or every field's default
 * as `name=value` pairs; nothing for a confirm or an open card, or a number
 * card with a field that has no default. */
export function defaultValues(part: QuestionPart): string[] {
  const options = part.options ?? []
  switch (part.kind) {
    case "single": {
      const option = options.find((o) => o.default)
      return option ? [option.value] : []
    }
    case "multi":
      return options.filter((o) => o.default).map((o) => o.value)
    case "number": {
      const fields = part.fields ?? []
      if (fields.length > 0) {
        const pairs = fields.flatMap((f) => (f.default != null ? [`${f.name}=${formatNumber(f.default)}`] : []))
        return pairs.length === fields.length ? pairs : []
      }
      const presets = part.presets ?? []
      const preset = presets.find((p) => p.tag === "default") ?? presets[0]
      return preset ? [formatNumber(preset.value)] : []
    }
    default:
      return []
  }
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
