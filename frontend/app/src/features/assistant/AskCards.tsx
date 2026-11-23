import { Check } from "lucide-react"
import { useContext, useId, useState } from "react"
import { AskContext, fieldValue, isPicked, toAnswers, type BatchState } from "./ask"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { EmbedCard } from "@/components/embed-card"
import type { Question } from "@/lib/api/types"
import { cn } from "@/lib/utils"

type Choice = Extract<Question, { kind: "choice" }>
type NumberQ = Extract<Question, { kind: "number" }>
type TextQ = Extract<Question, { kind: "text" }>

const eyebrow = (q: Question) =>
  q.position == null ? q.key : `${q.key} · ${q.position} / ${q.total}`

/** The cards of one assistant row's batch, after its text. */
export function AskCards({ messageId, questions }: { messageId: string; questions: Question[] }) {
  const ctx = useContext(AskContext)
  const state: BatchState = ctx.states.get(messageId) ?? "stale"
  const open = state === "live" && questions.length === 1
  const batch = state === "live" && questions.length > 1
  const picked = questions.filter((q) => isPicked(q, ctx.picks[q.id])).length
  const sendable = picked === questions.length || ctx.hasText

  return (
    <div className="flex flex-col gap-2">
      {questions.map((q) => (
        <AskCard key={q.id} question={q} state={state} soleOpen={open} />
      ))}
      {batch && (
        <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
          <span>
            {picked} of {questions.length} picked
          </span>
          <Button
            size="xs"
            className="max-md:min-h-11"
            aria-label="Send answers"
            disabled={!sendable || ctx.busy}
            onClick={() =>
              ctx.send(toAnswers(ctx.picks, { ownOnly: false }), {
                withText: true,
              })
            }
          >
            Send
          </Button>
        </div>
      )}
    </div>
  )
}

function AskCard({
  question: q,
  state,
  soleOpen,
}: {
  question: Question
  state: BatchState
  soleOpen: boolean
}) {
  const ctx = useContext(AskContext)
  const live = state === "live" && !ctx.busy
  const pickValues =
    state === "answered" ? (ctx.answers.get(q.id) ?? []) : (ctx.picks[q.id]?.values ?? [])
  return (
    <EmbedCard
      className={cn(
        "flex flex-col gap-2 p-3",
        (state === "drawn" || state === "stale") && "opacity-60",
      )}
    >
      <div className="flex items-center gap-1.5 text-2xs font-medium text-muted-foreground">
        {state === "answered" && <Check className="size-3 text-success" />}
        {eyebrow(q)}
      </div>
      <div className="text-sm font-medium text-foreground">{q.question}</div>
      {q.hint && <div className="text-xs text-muted-foreground">{q.hint}</div>}
      {q.kind === "choice" && (
        <ChoiceBody q={q} values={pickValues} live={live} soleOpen={soleOpen} />
      )}
      {q.kind === "number" && (
        <NumberBody q={q} values={pickValues} live={live} soleOpen={soleOpen} />
      )}
      {q.kind === "text" && <TextBody q={q} live={live} />}
    </EmbedCard>
  )
}

function ChoiceBody({
  q,
  values,
  live,
  soleOpen,
}: {
  q: Choice
  values: string[]
  live: boolean
  soleOpen: boolean
}) {
  const { setPick, send } = useContext(AskContext)
  const choose = (value: string) => {
    if (q.multiple) {
      setPick(q.id, values.includes(value) ? values.filter((v) => v !== value) : [...values, value])
    } else if (soleOpen) {
      send([{ question_id: q.id, values: [value] }])
    } else {
      setPick(q.id, [value])
    }
  }
  return (
    <>
      <div
        role={q.multiple ? "group" : "radiogroup"}
        aria-label={q.question}
        className="flex flex-col gap-1"
      >
        {q.options.map((o) => {
          const on = values.includes(o.value)
          return (
            <button
              key={o.value}
              type="button"
              role={q.multiple ? "checkbox" : "radio"}
              aria-checked={on}
              disabled={!live}
              onClick={() => choose(o.value)}
              className={cn(
                "flex w-full items-start gap-2 rounded-md border px-2.5 py-1.5 text-left max-md:min-h-11 max-md:items-center text-sm transition-colors focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none",
                on ? "border-primary bg-primary/5" : "border-border",
                live && "hover:bg-muted",
              )}
            >
              <span
                aria-hidden
                className={cn(
                  "mt-0.5 flex size-3.5 shrink-0 max-md:mt-0 items-center justify-center border",
                  q.multiple ? "rounded-sm" : "rounded-full",
                  on ? "border-primary bg-primary text-primary-foreground" : "border-input",
                )}
              >
                {on && <Check className="size-2.5" />}
              </span>
              <span className="flex min-w-0 flex-col">
                <span className="text-foreground">{o.label}</span>
                {o.detail && <span className="text-xs text-muted-foreground">{o.detail}</span>}
              </span>
              {o.default && (
                <Badge variant="muted" size="sm" className="ml-auto">
                  default
                </Badge>
              )}
            </button>
          )
        })}
      </div>
      {q.multiple && soleOpen && (
        <div>
          <Button
            size="xs"
            className="max-md:min-h-11"
            disabled={!live || values.length === 0}
            onClick={() => send([{ question_id: q.id, values }])}
          >
            Continue
          </Button>
        </div>
      )}
    </>
  )
}

function NumberBody({
  q,
  values,
  live,
  soleOpen,
}: {
  q: NumberQ
  values: string[]
  live: boolean
  soleOpen: boolean
}) {
  const { setPick, send } = useContext(AskContext)
  const baseId = useId()
  const fields = q.fields ?? []
  const unit = q.unit ? <span className="text-xs text-muted-foreground">{q.unit}</span> : null
  // Typed text is kept as typed, only numbers reach the pick.
  const [typed, setTyped] = useState<Record<string, string>>({})
  const slots = fields.length > 0 ? fields.map((f) => f.name) : [""]
  const valueOf = (name: string): string => {
    if (name in typed) return typed[name]
    const v = values.find((x) => (name ? x.startsWith(`${name}=`) : true))
    return v ? (name ? v.slice(name.length + 1) : v) : ""
  }
  const edit = (name: string, text: string) => {
    const next = { ...typed, [name]: text }
    setTyped(next)
    const wire = (n: string) => (n ? fieldValue(n, next[n] ?? valueOf(n)) : (next[n] ?? valueOf(n)))
    const ready = slots.filter((n) => {
      const t = n in next ? next[n] : valueOf(n)
      return t.trim() !== "" && Number.isFinite(Number(t))
    })
    setPick(q.id, ready.map(wire))
  }
  const preset = (value: number) => {
    if (soleOpen) send([{ question_id: q.id, values: [String(value)] }])
    else {
      setTyped({ "": String(value) })
      setPick(q.id, [String(value)])
    }
  }
  const complete = isPicked(q, { values, touched: true })
  return (
    <>
      {q.presets && q.presets.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {q.presets.map((p) => (
            <Button
              key={p.value}
              variant="outline"
              size="xs"
              className="max-md:min-h-11"
              disabled={!live}
              onClick={() => preset(p.value)}
            >
              {p.value}
              {p.tag && <span className="text-muted-foreground">{p.tag}</span>}
            </Button>
          ))}
        </div>
      )}
      <div className="flex flex-col gap-1.5">
        {(fields.length > 0 ? fields : [{ name: "", label: q.question }]).map((f) => (
          <div key={f.name} className="flex items-center gap-2 text-sm">
            {fields.length > 0 && (
              <Label
                htmlFor={`${baseId}-${f.name}`}
                className="w-20 shrink-0 text-muted-foreground"
              >
                {f.label}
              </Label>
            )}
            <Input
              id={`${baseId}-${f.name}`}
              type="number"
              inputMode="decimal"
              aria-label={fields.length > 0 ? undefined : f.label}
              className="max-w-32 max-md:h-11"
              disabled={!live}
              value={valueOf(f.name)}
              onChange={(e) => edit(f.name, e.target.value)}
            />
            {unit}
          </div>
        ))}
      </div>
      {soleOpen && (
        <div>
          <Button
            size="xs"
            className="max-md:min-h-11"
            disabled={!live || !complete}
            onClick={() => send([{ question_id: q.id, values }])}
          >
            Continue
          </Button>
        </div>
      )}
    </>
  )
}

function TextBody({ q, live }: { q: TextQ; live: boolean }) {
  const { fillComposer } = useContext(AskContext)
  const readings = q.readings ?? []
  if (readings.length === 0) return null
  return (
    <div className="flex flex-wrap gap-1.5">
      {readings.map((r) => (
        <Button
          key={r}
          variant="outline"
          size="xs"
          className="max-md:min-h-11"
          disabled={!live}
          onClick={() => fillComposer(r)}
        >
          {r}
        </Button>
      ))}
    </div>
  )
}
