/**
 * A `question` chat part: one scoping question the assistant asked as a card
 * (the interview widgets designed 2026-10-12). The eyebrow names the key and
 * its place among the interview's keys, the options are full-width rows with
 * a radio or square mark, one line of detail and a `default` pill, and the
 * footer says the composer stays live. Each kind answers its own way: a
 * single row answers at once, a multi set and a number go with Continue, a
 * confirm is yes or an objection typed into the composer, an open card
 * offers readings as chips. An answered card compacts to its chosen row and
 * stands in for the user bubble; an older card nobody answered goes inert.
 * In a batch (several cards on one reply) a card's answer is a pick the
 * card keeps showing: it starts as what the card shows chosen (its
 * defaults), a multi or number card reports every change rather than
 * waiting for a button, and `QuestionBatchFooter` sends them all at once.
 */
import { ArrowRight, Check, PenLine } from "lucide-react"
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import type { AnswerPart, QuestionPart } from "@/lib/api/client"
import { cn } from "@/lib/utils"
import { answerLabel, defaultValues, eyebrow, formatNumber } from "./question"

/** What a live card sends: the chosen values, or a lead-in for the composer. */
export interface QuestionCardActions {
  /** Posts the chosen values as the answer to this card. */
  onAnswer: (values: string[]) => void
  /** Puts `leadIn` in the composer for the user to finish, the typed path. */
  onTypeInstead: (leadIn: string) => void
}

export type QuestionCardState =
  /** The latest card, the turn complete: the rows take clicks. */
  | "live"
  /** The latest card while its turn still streams: drawn, not yet clickable. */
  | "pending"
  /** Answered on the card or by typing: compacted to its answer. */
  | "answered"
  /** An older card never answered: faded, the conversation moved on. */
  | "stale"

/** The generated types mark the list fields optional; the backend always sends them. */
const optionsOf = (part: QuestionPart) => part.options ?? []
const presetsOf = (part: QuestionPart) => part.presets ?? []
const fieldsOf = (part: QuestionPart) => part.fields ?? []
const valuesOf = (answer: AnswerPart) => answer.values ?? []

const CARD = "mt-1 w-full max-w-xl overflow-hidden rounded-lg border border-border bg-card text-sm text-card-foreground"
const EYEBROW = "text-2xs tracking-wide text-muted-foreground tabular-nums"
const ROW =
  "flex w-full items-start gap-2.5 border-t border-border/60 px-3.5 py-2.5 text-left text-sm leading-snug text-foreground outline-none transition-colors enabled:hover:bg-list-item-hover focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-default"
const FOOT = "flex items-center gap-2 border-t border-border/60 px-3.5 py-2 text-xs text-muted-foreground"
const CHIP =
  "inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-xs outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-default"
const CHIP_OFF = "border-border bg-background text-foreground enabled:hover:border-primary enabled:hover:text-primary"
const CHIP_ON = "border-primary bg-primary/10 font-medium text-primary"

/** The cards of one reply answered together: how many have a pick (a card's
 * defaults count from the start), and the send. */
export interface QuestionBatch {
  total: number
  picked: number
  busy?: boolean
  /** Posts every card's pick as one message. */
  onSend: () => void
}

/** The props a card's body reads: whether its rows take clicks, what to call
 * with an answer, the pick recorded so far in a batch, and whether an answer
 * is such a pick (kept on the card, reported as it changes) rather than sent
 * at once. */
interface BodyProps {
  part: QuestionPart
  live: boolean
  actions?: QuestionCardActions
  picked?: string[]
  batch?: boolean
}

export function QuestionCard({
  part,
  state,
  answer,
  actions,
  picked,
  batch,
}: {
  part: QuestionPart
  state: QuestionCardState
  answer?: AnswerPart
  actions?: QuestionCardActions
  /** In a batch, the values the user picked on this card so far. */
  picked?: string[]
  /** True when the card sits in a batch: an answer is a pick, sent by the batch's footer. */
  batch?: boolean
}) {
  if (state === "answered" && answer) return <AnsweredCard part={part} answer={answer} />
  if (state === "stale") return <StaleCard part={part} />
  const live = state === "live" && actions !== undefined
  return (
    <div data-slot="question-card" data-state={state} data-key={part.key} data-picked={picked && picked.length > 0 ? "" : undefined} className={CARD}>
      <div className="flex flex-col gap-0.5 px-3.5 pt-2.5 pb-2">
        <div className={EYEBROW}>{eyebrow(part)}</div>
        <div className="font-medium">{part.question}</div>
      </div>
      <Body part={part} live={live} actions={actions} picked={picked} batch={batch} />
    </div>
  )
}

/** Under a reply's batch of cards: the count with a pick so far and the one
 * Send for them all, enabled once every card has one, which cards with a
 * default have from the start; the composer stays the way to answer the rest
 * in words. */
export function QuestionBatchFooter({ batch }: { batch: QuestionBatch }) {
  const done = batch.picked === batch.total
  return (
    <div data-slot="question-batch" className="mt-1 flex w-full max-w-xl items-center gap-3 px-1 text-xs text-muted-foreground">
      <span className="grow">{done ? "All picked." : `${batch.picked} of ${batch.total} picked · or type below for the rest.`}</span>
      <Button type="button" variant={done ? "default" : "outline"} size="sm" shape="pill" disabled={!done || batch.busy} onClick={batch.onSend}>
        <Check data-icon="inline-start" />
        Send answers
      </Button>
    </div>
  )
}

function Body(props: BodyProps) {
  switch (props.part.kind) {
    case "single":
      return <SingleBody {...props} />
    case "multi":
      return <MultiBody {...props} />
    case "number":
      return <NumberBody {...props} />
    case "confirm":
      return <ConfirmBody {...props} />
    case "open":
      return <OpenBody {...props} />
    default:
      return null
  }
}

/** The empty radio or square mark, filled when `on`. */
function Mark({ shape, on }: { shape: "radio" | "square"; on?: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        "mt-0.5 flex size-4 shrink-0 items-center justify-center border",
        shape === "radio" ? "rounded-full" : "rounded-sm",
        on ? "border-primary bg-primary text-primary-foreground" : "border-muted-foreground/50",
      )}
    >
      {on && (shape === "radio" ? <span className="size-1.5 rounded-full bg-primary-foreground" /> : <Check className="size-3" strokeWidth={3} />)}
    </span>
  )
}

function OptionText({ label, detail, isDefault }: { label: string; detail: string; isDefault: boolean }) {
  return (
    <span className="flex min-w-0 grow flex-col gap-0.5">
      <span className="flex items-center gap-2">
        <span>{label}</span>
        {isDefault && <span className="rounded-full bg-muted px-1.5 text-2xs text-muted-foreground">default</span>}
      </span>
      {detail && <span className="text-xs text-muted-foreground">{detail}</span>}
    </span>
  )
}

function Footer({ part, fallback, children }: { part: QuestionPart; fallback: string; children?: React.ReactNode }) {
  return (
    <div className={FOOT}>
      <PenLine className="size-3.5 shrink-0" aria-hidden />
      <span className="grow">{part.hint ?? fallback}</span>
      {children}
    </div>
  )
}

function SingleBody({ part, live, actions, picked }: BodyProps) {
  return (
    <>
      {optionsOf(part).map((o) => {
        const on = picked?.includes(o.value) ?? false
        return (
          <button key={o.value} type="button" aria-pressed={on} className={cn(ROW, on && "bg-primary/5")} disabled={!live} onClick={() => actions?.onAnswer([o.value])}>
            <Mark shape="radio" on={on} />
            <OptionText label={o.label} detail={o.detail} isDefault={o.default} />
          </button>
        )
      })}
      <Footer part={part} fallback="Something else? Just type it below." />
    </>
  )
}

/** The checked set in a batch is a pick: each toggle reports it, so the
 * footer's Send always has the card as it stands and no Done is needed. */
function MultiBody({ part, live, actions, picked, batch }: BodyProps) {
  const [chosen, setChosen] = useState<string[]>(() => picked ?? defaultValues(part))
  const ordered = (set: string[]) => optionsOf(part).filter((o) => set.includes(o.value)).map((o) => o.value)
  const toggle = (value: string) => {
    const next = chosen.includes(value) ? chosen.filter((v) => v !== value) : [...chosen, value]
    setChosen(next)
    if (batch) actions?.onAnswer(ordered(next))
  }
  return (
    <>
      {optionsOf(part).map((o) => {
        const on = chosen.includes(o.value)
        return (
          <button
            key={o.value}
            type="button"
            role="checkbox"
            aria-checked={on}
            className={cn(ROW, on && "bg-primary/5")}
            disabled={!live}
            onClick={() => toggle(o.value)}
          >
            <Mark shape="square" on={on} />
            <OptionText label={o.label} detail={o.detail} isDefault={o.default} />
          </button>
        )
      })}
      <Footer part={part} fallback={`${ordered(chosen).length} selected`}>
        {!batch && (
          <Button type="button" size="xs" shape="pill" disabled={!live || chosen.length === 0} onClick={() => actions?.onAnswer(ordered(chosen))}>
            Continue
          </Button>
        )}
      </Footer>
    </>
  )
}

/** The value in a batch is a pick: every edit reports it, complete or not (an
 * empty report is no pick), and a row (the `none` of a cap) replaces it. */
function NumberBody({ part, live, actions, picked, batch }: BodyProps) {
  const preset = presetsOf(part).find((p) => p.tag === "default") ?? presetsOf(part)[0]
  const pickedRow = batch ? optionsOf(part).find((o) => picked?.[0] === o.value) : undefined
  const pickedRows = Object.fromEntries((picked ?? []).flatMap((v) => (v.includes("=") ? [v.split("=") as [string, string]] : [])))
  const [value, setValue] = useState(picked?.[0] && !picked[0].includes("=") && !pickedRow ? picked[0] : preset ? formatNumber(preset.value) : "")
  const [rows, setRows] = useState<Record<string, string>>(() =>
    Object.fromEntries(fieldsOf(part).map((f) => [f.name, pickedRows[f.name] ?? (f.default != null ? formatNumber(f.default) : "")])),
  )
  const perHorizon = fieldsOf(part).length > 0
  const valuesIn = (v: string, r: Record<string, string>): string[] => {
    if (perHorizon) return fieldsOf(part).every((f) => r[f.name]?.trim() !== "") ? fieldsOf(part).map((f) => `${f.name}=${r[f.name].trim()}`) : []
    return v.trim() !== "" ? [v.trim()] : []
  }
  const edit = (v: string, r: Record<string, string>) => {
    setValue(v)
    setRows(r)
    if (batch) actions?.onAnswer(valuesIn(v, r))
  }
  const complete = valuesIn(value, rows).length > 0
  return (
    <>
      {perHorizon ? (
        <div className="flex flex-col gap-1.5 px-3.5 pb-3 text-xs">
          <div className="flex items-center gap-4 text-muted-foreground">
            <span className="w-12">{fieldsOf(part).length > 1 ? "Year" : ""}</span>
            <span className="grow">Shipped default</span>
            <span>Value</span>
          </div>
          {fieldsOf(part).map((f) => (
            <FieldRow key={f.name} field={f} unit={part.unit} value={rows[f.name] ?? ""} live={live} onChange={(v) => edit(value, { ...rows, [f.name]: v })} />
          ))}
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2 px-3.5 pb-3">
          {presetsOf(part).map((p) => {
            const text = formatNumber(p.value)
            const on = !pickedRow && value === text
            return (
              <button key={text} type="button" aria-pressed={on} className={cn(CHIP, on ? CHIP_ON : CHIP_OFF)} disabled={!live} onClick={() => edit(text, rows)}>
                {text}
                {p.tag && <span className={cn("text-2xs", on ? "text-primary/80" : "text-muted-foreground")}>{p.tag}</span>}
              </button>
            )
          })}
          <label className="ml-auto flex items-center gap-1.5 text-xs text-muted-foreground">
            <Input type="number" aria-label={part.unit ? `${part.key} in ${part.unit}` : part.key} value={value} disabled={!live} onChange={(e) => edit(e.target.value, rows)} className="h-8 w-24 text-sm tabular-nums" />
            {part.unit && <span>{part.unit}</span>}
          </label>
        </div>
      )}
      {optionsOf(part).map((o) => {
        const on = pickedRow?.value === o.value
        return (
          <button key={o.value} type="button" aria-pressed={on} className={cn(ROW, on && "bg-primary/5")} disabled={!live} onClick={() => actions?.onAnswer([o.value])}>
            <Mark shape="radio" on={on} />
            <OptionText label={o.label} detail={o.detail} isDefault={o.default} />
          </button>
        )
      })}
      <Footer part={part} fallback="Another value? Type it below.">
        {!batch && (
          <Button type="button" size="xs" shape="pill" disabled={!live || !complete} onClick={() => actions?.onAnswer(valuesIn(value, rows))}>
            Continue
          </Button>
        )}
      </Footer>
    </>
  )
}

function FieldRow({ field, unit, value, live, onChange }: { field: NonNullable<QuestionPart["fields"]>[number]; unit: string | null | undefined; value: string; live: boolean; onChange: (v: string) => void }) {
  const suffix = unit ? ` ${unit}` : ""
  return (
    <div className="flex items-center gap-4">
      <span className="w-12 text-sm tabular-nums">{field.label}</span>
      <span className="grow text-muted-foreground tabular-nums">{field.default != null ? `${formatNumber(field.default)}${suffix}` : "—"}</span>
      <label className="flex items-center gap-1.5 text-muted-foreground">
        <Input type="number" aria-label={`${field.label}${unit ? ` in ${unit}` : ""}`} value={value} disabled={!live} onChange={(e) => onChange(e.target.value)} className="h-8 w-20 text-sm tabular-nums" />
        {unit && <span>{unit}</span>}
      </label>
    </div>
  )
}

function ConfirmBody({ part, live, actions }: BodyProps) {
  const [yes, objection] = optionsOf(part)
  return (
    <div className="flex flex-wrap items-center gap-2 px-3.5 pb-3">
      <Button type="button" size="sm" shape="pill" disabled={!live} onClick={() => actions?.onAnswer([yes?.value ?? "yes"])}>
        <Check data-icon="inline-start" />
        {yes?.label ?? "Looks right"}
      </Button>
      <button
        type="button"
        className={cn(CHIP, CHIP_OFF)}
        disabled={!live}
        onClick={() => actions?.onTypeInstead(objection?.detail || `${(objection?.label ?? "Something is off").replace(/…$/, "")}: `)}
      >
        {objection?.label ?? "Something is off…"}
      </button>
    </div>
  )
}

function OpenBody({ part, live, actions, picked }: BodyProps) {
  return (
    <>
      {optionsOf(part).length > 0 && (
        <div className="flex flex-col items-start gap-2 px-3.5 pb-3">
          {optionsOf(part).map((o) => (
            <button key={o.value} type="button" title={o.detail || undefined} aria-pressed={picked?.includes(o.value) ?? false} className={cn(CHIP, picked?.includes(o.value) ? CHIP_ON : CHIP_OFF, "h-auto min-h-8 py-1.5 text-left")} disabled={!live} onClick={() => actions?.onAnswer([o.value])}>
              <ArrowRight className="size-3.5 shrink-0" aria-hidden />
              <span>{o.label}</span>
            </button>
          ))}
        </div>
      )}
      <Footer part={part} fallback="Or write your own below; the box is waiting for it." />
    </>
  )
}

function AnsweredCard({ part, answer }: { part: QuestionPart; answer: AnswerPart }) {
  return (
    <div data-slot="question-card" data-state="answered" data-key={part.key} className="mt-1 flex w-full max-w-xl items-center gap-2.5 rounded-lg border border-border bg-muted/40 px-3.5 py-2 text-sm">
      <Check className="size-4 shrink-0 text-primary" strokeWidth={2.5} aria-hidden />
      <div className="flex min-w-0 flex-col">
        <span className={EYEBROW}>{part.key.replaceAll("_", " ")}</span>
        <span className={cn(valuesOf(answer).length === 0 && "text-muted-foreground")}>{answerLabel(part, answer)}</span>
      </div>
    </div>
  )
}

function StaleCard({ part }: { part: QuestionPart }) {
  return (
    <div data-slot="question-card" data-state="stale" data-key={part.key} className={cn(CARD, "opacity-60")}>
      <div className="flex flex-col gap-0.5 px-3.5 pt-2.5 pb-2">
        <div className={EYEBROW}>{eyebrow(part)}</div>
        <div className="font-medium">{part.question}</div>
      </div>
      {optionsOf(part).map((o) => (
        <div key={o.value} className={ROW}>
          <Mark shape={part.kind === "multi" ? "square" : "radio"} />
          <OptionText label={o.label} detail={o.detail} isDefault={o.default} />
        </div>
      ))}
      <div className={FOOT}>Not answered here; the conversation moved on below.</div>
    </div>
  )
}
