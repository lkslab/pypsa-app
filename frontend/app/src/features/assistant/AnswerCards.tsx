import { Check } from "lucide-react"
import { useContext, type ReactNode } from "react"
import { AskContext } from "./ask"
import { EmbedCard } from "@/components/embed-card"
import type { AnswerPart, Question } from "@/lib/api/types"

/** What the user chose, as the compact card's lines. */
function chosen(q: Question, values: string[]): ReactNode {
  if (values.length === 0) return "answered in your own words below"
  if (q.kind === "choice") {
    return values.map((v) => q.options.find((o) => o.value === v)!.label).join(", ")
  }
  if (q.kind === "number") {
    const unit = q.unit ? ` ${q.unit}` : ""
    const fields = q.fields ?? []
    const amount = (n: string) => <span className="whitespace-nowrap">{`${n}${unit}`}</span>
    if (fields.length === 0) {
      return values.map((v, i) => <div key={i}>{amount(v)}</div>)
    }
    return values.map((v) => {
      const [name, num] = v.split("=")
      return (
        <div key={name}>
          {fields.find((f) => f.name === name)!.label}: {amount(num)}
        </div>
      )
    })
  }
  return values.join(", ")
}

/** The compact cards of a user row's answers, in batch order. */
export function AnswerCards({ answers }: { answers: AnswerPart[] }) {
  const { questions } = useContext(AskContext)
  return (
    <div data-testid="answer-cards" className="flex w-full flex-col gap-1.5">
      {answers.map((a) => (
        <EmbedCard key={a.question_id} className="flex items-start gap-2 px-3 py-2 text-sm">
          <Check className="mt-0.5 size-3.5 shrink-0 text-success" />
          <div className="min-w-0">
            <div className="text-2xs font-medium text-muted-foreground">{a.key}</div>
            <div className="text-foreground">{chosen(questions.get(a.question_id)!, a.values)}</div>
          </div>
        </EmbedCard>
      ))}
    </div>
  )
}
