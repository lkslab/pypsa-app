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
 */
import { ArrowRight, Check, PenLine } from "lucide-react"
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import type { AnswerPart, QuestionPart } from "@/lib/api/client"
import { cn } from "@/lib/utils"
import { answerLabel, eyebrow } from "./question"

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

export function QuestionCard({
  part,
  state,
  answer,
  actions,
}: {
  part: QuestionPart
  state: QuestionCardState
  answer?: AnswerPart
  actions?: QuestionCardActions
}) {
  if (state === "answered" && answer) return <AnsweredCard part={part} answer={answer} />
  if (state === "stale") return <StaleCard part={part} />
  const live = state === "live" && actions !== undefined
  return (
    <div data-slot="question-card" data-state={state} data-key={part.key} className={CARD}>
      <div className="flex flex-col gap-0.5 px-3.5 pt-2.5 pb-2">
        <div className={EYEBROW}>{eyebrow(part)}</div>
        <div className="font-medium">{part.question}</div>
      </div>
      <Body part={part} live={live} actions={actions} />
    </div>
  )
}

function Body({ part, live, actions }: { part: QuestionPart; live: boolean; actions?: QuestionCardActions }) {
  switch (part.kind) {
    case "single":
      return <SingleBody part={part} live={live} actions={actions} />
    case "multi":
      return <MultiBody part={part} live={live} actions={actions} />
    case "number":
      return <NumberBody part={part} live={live} actions={actions} />
    case "confirm":
      return <ConfirmBody part={part} live={live} actions={actions} />
    case "open":
      return <OpenBody part={part} live={live} actions={actions} />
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

function SingleBody({ part, live, actions }: { part: QuestionPart; live: boolean; actions?: QuestionCardActions }) {
  return (
    <>
      {optionsOf(part).map((o) => (
        <button key={o.value} type="button" className={ROW} disabled={!live} onClick={() => actions?.onAnswer([o.value])}>
          <Mark shape="radio" />
          <OptionText label={o.label} detail={o.detail} isDefault={o.default} />
        </button>
      ))}
      <Footer part={part} fallback="Something else? Just type it below." />
    </>
  )
}

function MultiBody({ part, live, actions }: { part: QuestionPart; live: boolean; actions?: QuestionCardActions }) {
  const [chosen, setChosen] = useState<string[]>(() => optionsOf(part).filter((o) => o.default).map((o) => o.value))
  const toggle = (value: string) =>
    setChosen((cur) => (cur.includes(value) ? cur.filter((v) => v !== value) : [...cur, value]))
  const ordered = optionsOf(part).filter((o) => chosen.includes(o.value)).map((o) => o.value)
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
      <Footer part={part} fallback={`${ordered.length} selected`}>
        <Button type="button" size="xs" shape="pill" disabled={!live || ordered.length === 0} onClick={() => actions?.onAnswer(ordered)}>
          Continue
        </Button>
      </Footer>
    </>
  )
}

function formatNumber(value: number): string {
  return Number.isInteger(value) ? String(value) : String(Math.round(value * 100) / 100)
}

function NumberBody({ part, live, actions }: { part: QuestionPart; live: boolean; actions?: QuestionCardActions }) {
  const preset = presetsOf(part).find((p) => p.tag === "default") ?? presetsOf(part)[0]
  const [value, setValue] = useState(preset ? formatNumber(preset.value) : "")
  const [rows, setRows] = useState<Record<string, string>>(() =>
    Object.fromEntries(fieldsOf(part).map((f) => [f.name, f.default != null ? formatNumber(f.default) : ""])),
  )
  const perHorizon = fieldsOf(part).length > 0
  const complete = perHorizon ? fieldsOf(part).every((f) => rows[f.name]?.trim() !== "") : value.trim() !== ""
  const send = () =>
    actions?.onAnswer(perHorizon ? fieldsOf(part).map((f) => `${f.name}=${rows[f.name].trim()}`) : [value.trim()])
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
            <FieldRow key={f.name} field={f} unit={part.unit} value={rows[f.name] ?? ""} live={live} onChange={(v) => setRows((cur) => ({ ...cur, [f.name]: v }))} />
          ))}
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2 px-3.5 pb-3">
          {presetsOf(part).map((p) => {
            const text = formatNumber(p.value)
            const on = value === text
            return (
              <button key={text} type="button" aria-pressed={on} className={cn(CHIP, on ? CHIP_ON : CHIP_OFF)} disabled={!live} onClick={() => setValue(text)}>
                {text}
                {p.tag && <span className={cn("text-2xs", on ? "text-primary/80" : "text-muted-foreground")}>{p.tag}</span>}
              </button>
            )
          })}
          <label className="ml-auto flex items-center gap-1.5 text-xs text-muted-foreground">
            <Input type="number" aria-label={part.unit ? `${part.key} in ${part.unit}` : part.key} value={value} disabled={!live} onChange={(e) => setValue(e.target.value)} className="h-8 w-24 text-sm tabular-nums" />
            {part.unit && <span>{part.unit}</span>}
          </label>
        </div>
      )}
      {optionsOf(part).map((o) => (
        <button key={o.value} type="button" className={ROW} disabled={!live} onClick={() => actions?.onAnswer([o.value])}>
          <Mark shape="radio" />
          <OptionText label={o.label} detail={o.detail} isDefault={o.default} />
        </button>
      ))}
      <Footer part={part} fallback="Another value? Type it below.">
        <Button type="button" size="xs" shape="pill" disabled={!live || !complete} onClick={send}>
          Continue
        </Button>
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

function ConfirmBody({ part, live, actions }: { part: QuestionPart; live: boolean; actions?: QuestionCardActions }) {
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

function OpenBody({ part, live, actions }: { part: QuestionPart; live: boolean; actions?: QuestionCardActions }) {
  return (
    <>
      {optionsOf(part).length > 0 && (
        <div className="flex flex-col items-start gap-2 px-3.5 pb-3">
          {optionsOf(part).map((o) => (
            <button key={o.value} type="button" title={o.detail || undefined} className={cn(CHIP, CHIP_OFF, "h-auto min-h-8 py-1.5 text-left")} disabled={!live} onClick={() => actions?.onAnswer([o.value])}>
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
