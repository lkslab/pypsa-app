/**
 * `QuestionCard` in isolation: each kind's live shape and what it posts, the
 * compacted answered state, and the inert older card.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { AnswerPart, QuestionPart } from "@/lib/api/client"
import { QuestionBatchFooter, QuestionCard, type QuestionCardActions } from "./QuestionCard"
import { answerLabel, defaultValues, eyebrow } from "./question"

function card(over: Partial<QuestionPart> = {}): QuestionPart {
  return {
    type: "question",
    id: "c1",
    key: "sectors",
    position: 4,
    total: 14,
    question: "Which sectors does the study couple?",
    kind: "single",
    options: [
      { value: "all", label: "All sectors coupled", detail: "The default: every sector on.", default: true },
      { value: "electricity", label: "Electricity only", detail: "The power sector alone.", default: false },
    ],
    presets: [],
    fields: [],
    unit: null,
    hint: null,
    ...over,
  }
}

function actions(): QuestionCardActions {
  return { onAnswer: vi.fn(), onTypeInstead: vi.fn() }
}

describe("QuestionCard", () => {
  it("draws the eyebrow, the question, each option with its detail and the default pill", () => {
    render(<QuestionCard part={card()} state="live" actions={actions()} />)

    expect(screen.getByText("4 / 14 · sectors")).toBeInTheDocument()
    expect(screen.getByText("Which sectors does the study couple?")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /All sectors coupled/ })).toHaveTextContent("default")
    expect(screen.getByText("The power sector alone.")).toBeInTheDocument()
    expect(screen.getByText("Something else? Just type it below.")).toBeInTheDocument()
  })

  it("answers a single card with the clicked option's value", async () => {
    const a = actions()
    render(<QuestionCard part={card()} state="live" actions={a} />)

    await userEvent.click(screen.getByRole("button", { name: /Electricity only/ }))

    expect(a.onAnswer).toHaveBeenCalledWith(["electricity"])
  })

  it("sends a multi card's checked set on Continue, defaults preselected", async () => {
    const a = actions()
    render(
      <QuestionCard
        part={card({
          kind: "multi",
          options: [
            { value: "heat", label: "Heat", detail: "", default: true },
            { value: "industry", label: "Industry", detail: "", default: false },
            { value: "transport", label: "Transport", detail: "", default: false },
          ],
        })}
        state="live"
        actions={a}
      />,
    )

    expect(screen.getByRole("checkbox", { name: /Heat/ })).toBeChecked()
    expect(screen.getByText("1 selected")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("checkbox", { name: /Industry/ }))
    expect(screen.getByText("2 selected")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Continue" }))

    expect(a.onAnswer).toHaveBeenCalledWith(["heat", "industry"])
  })

  it("refuses to continue a multi card with nothing checked", async () => {
    const a = actions()
    render(
      <QuestionCard
        part={card({
          kind: "multi",
          options: [
            { value: "heat", label: "Heat", detail: "", default: false },
            { value: "industry", label: "Industry", detail: "", default: false },
          ],
        })}
        state="live"
        actions={a}
      />,
    )

    expect(screen.getByRole("button", { name: "Continue" })).toBeDisabled()
  })

  it("answers a number card from a preset chip or the typed value, with its unit", async () => {
    const a = actions()
    render(
      <QuestionCard
        part={card({
          key: "spatial_resolution",
          position: 9,
          kind: "number",
          question: "How many nodes?",
          options: [],
          presets: [
            { value: 40, tag: "floor" },
            { value: 50, tag: "default" },
            { value: 100, tag: null },
          ],
          unit: "nodes",
        })}
        state="live"
        actions={a}
      />,
    )

    const input = screen.getByRole("spinbutton", { name: "spatial_resolution in nodes" })
    expect(input).toHaveValue(50)
    await userEvent.click(screen.getByRole("button", { name: /^100/ }))
    expect(input).toHaveValue(100)
    await userEvent.clear(input)
    await userEvent.type(input, "64")
    await userEvent.click(screen.getByRole("button", { name: "Continue" }))

    expect(a.onAnswer).toHaveBeenCalledWith(["64"])
  })

  it("answers a per-horizon number card as field=value pairs, or with its none row", async () => {
    const a = actions()
    render(
      <QuestionCard
        part={card({
          key: "emissions_target",
          position: 11,
          kind: "number",
          question: "How much below 1990?",
          presets: [],
          fields: [
            { name: "2030", label: "2030", default: 55 },
            { name: "2040", label: "2040", default: 88 },
          ],
          unit: "%",
          options: [{ value: "none", label: "No cap, an uncapped run", detail: "", default: false }],
        })}
        state="live"
        actions={a}
      />,
    )

    const field2040 = screen.getByRole("spinbutton", { name: "2040 in %" })
    expect(field2040).toHaveValue(88)
    await userEvent.clear(field2040)
    await userEvent.type(field2040, "95")
    await userEvent.click(screen.getByRole("button", { name: "Continue" }))
    expect(a.onAnswer).toHaveBeenCalledWith(["2030=55", "2040=95"])

    await userEvent.click(screen.getByRole("button", { name: /No cap/ }))
    expect(a.onAnswer).toHaveBeenLastCalledWith(["none"])
  })

  it("confirms with yes, or hands the composer the objection's lead-in", async () => {
    const a = actions()
    render(
      <QuestionCard
        part={card({ key: "assumptions", position: null, kind: "confirm", question: "Does the cost chart look right?", options: [] })}
        state="live"
        actions={a}
      />,
    )

    expect(screen.getByText("assumptions")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Looks right" }))
    expect(a.onAnswer).toHaveBeenCalledWith(["yes"])
    await userEvent.click(screen.getByRole("button", { name: "Something is off…" }))
    expect(a.onTypeInstead).toHaveBeenCalledWith("Something is off: ")
  })

  it("offers an open card's readings as chips and points at the composer", async () => {
    const a = actions()
    render(
      <QuestionCard
        part={card({
          key: "extraction",
          position: 12,
          kind: "open",
          question: "What answers the question?",
          options: [{ value: "lcoh", label: "Levelised cost of heat per region", detail: "", default: false }],
        })}
        state="live"
        actions={a}
      />,
    )

    expect(screen.getByText("Or write your own below; the box is waiting for it.")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /Levelised cost/ }))
    expect(a.onAnswer).toHaveBeenCalledWith(["lcoh"])
  })

  it("keeps a pending card's rows disabled", () => {
    render(<QuestionCard part={card()} state="pending" />)
    expect(screen.getByRole("button", { name: /Electricity only/ })).toBeDisabled()
  })

  it("compacts an answered card to its chosen row and repeats no option", () => {
    const answer: AnswerPart = { type: "answer", question_id: "c1", key: "sectors", values: ["electricity"] }
    render(<QuestionCard part={card()} state="answered" answer={answer} />)

    expect(screen.getByText("Electricity only")).toBeInTheDocument()
    expect(screen.queryByText("All sectors coupled")).not.toBeInTheDocument()
    expect(screen.queryByRole("button")).not.toBeInTheDocument()
    expect(document.querySelector('[data-slot="question-card"]')).toHaveAttribute("data-state", "answered")
  })

  it("says a typed answer went below", () => {
    const answer: AnswerPart = { type: "answer", question_id: "c1", key: "sectors", values: [] }
    render(<QuestionCard part={card()} state="answered" answer={answer} />)
    expect(screen.getByText("Answered in your own words below")).toBeInTheDocument()
  })

  it("goes inert once the conversation moved on past it", () => {
    render(<QuestionCard part={card()} state="stale" />)
    expect(screen.getByText("Not answered here; the conversation moved on below.")).toBeInTheDocument()
    expect(screen.queryByRole("button")).not.toBeInTheDocument()
  })

  it("shows the pick a batch recorded and lets it change", async () => {
    const a = actions()
    render(<QuestionCard part={card()} state="live" actions={a} picked={["electricity"]} batch />)

    expect(screen.getByRole("button", { name: /Electricity only/ })).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByRole("button", { name: /All sectors/ })).toHaveAttribute("aria-pressed", "false")
    expect(document.querySelector('[data-slot="question-card"]')).toHaveAttribute("data-picked")
    await userEvent.click(screen.getByRole("button", { name: /All sectors/ }))
    expect(a.onAnswer).toHaveBeenCalledWith(["all"])
  })

  it("starts a batch multi card from its pick and reports each toggle, with no button to press", async () => {
    const a = actions()
    render(
      <QuestionCard
        part={card({ kind: "multi", options: [{ value: "heat", label: "Heat", detail: "", default: true }, { value: "industry", label: "Industry", detail: "", default: false }] })}
        state="live"
        actions={a}
        picked={["industry"]}
        batch
      />,
    )
    expect(screen.getByRole("checkbox", { name: /Industry/ })).toHaveAttribute("aria-checked", "true")
    expect(screen.getByRole("checkbox", { name: /Heat/ })).toHaveAttribute("aria-checked", "false")
    expect(screen.queryByRole("button", { name: /Done|Continue/ })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("checkbox", { name: /Heat/ }))
    expect(a.onAnswer).toHaveBeenLastCalledWith(["heat", "industry"])
    await userEvent.click(screen.getByRole("checkbox", { name: /Industry/ }))
    await userEvent.click(screen.getByRole("checkbox", { name: /Heat/ }))
    expect(a.onAnswer).toHaveBeenLastCalledWith([])
    expect(screen.getByText("0 selected")).toBeInTheDocument()
  })

  it("reports a batch number card's every edit, nothing while it is blank, and marks its picked row", async () => {
    const a = actions()
    const part = card({
      key: "spatial_resolution",
      kind: "number",
      presets: [{ value: 10, tag: "default" }, { value: 20, tag: null }],
      unit: "nodes",
      options: [{ value: "none", label: "No cap", detail: "", default: false }],
    })
    const { rerender } = render(<QuestionCard part={part} state="live" actions={a} picked={["10"]} batch />)
    expect(screen.queryByRole("button", { name: /Done|Continue/ })).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: /^10/ })).toHaveAttribute("aria-pressed", "true")

    await userEvent.click(screen.getByRole("button", { name: /^20/ }))
    expect(a.onAnswer).toHaveBeenLastCalledWith(["20"])
    const input = screen.getByRole("spinbutton", { name: "spatial_resolution in nodes" })
    await userEvent.clear(input)
    expect(a.onAnswer).toHaveBeenLastCalledWith([])
    await userEvent.type(input, "64")
    expect(a.onAnswer).toHaveBeenLastCalledWith(["64"])

    await userEvent.click(screen.getByRole("button", { name: /No cap/ }))
    expect(a.onAnswer).toHaveBeenLastCalledWith(["none"])
    rerender(<QuestionCard part={part} state="live" actions={a} picked={["none"]} batch />)
    expect(screen.getByRole("button", { name: /No cap/ })).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByRole("button", { name: /^20/ })).toHaveAttribute("aria-pressed", "false")
  })
})

describe("QuestionBatchFooter", () => {
  it("counts the picks and sends only once every card has one", async () => {
    const onSend = vi.fn()
    const { rerender } = render(<QuestionBatchFooter batch={{ total: 3, picked: 1, onSend }} />)
    expect(screen.getByText("1 of 3 picked · or type below for the rest.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /Send answers/ })).toBeDisabled()

    rerender(<QuestionBatchFooter batch={{ total: 3, picked: 3, onSend }} />)
    expect(screen.getByText("All picked.")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /Send answers/ }))
    expect(onSend).toHaveBeenCalledOnce()
  })
})

describe("question helpers", () => {
  it("starts a card from what it shows chosen: its defaults, or nothing", () => {
    expect(defaultValues(card())).toEqual(["all"])
    expect(defaultValues(card({ options: [{ value: "a", label: "A", detail: "", default: false }] }))).toEqual([])
    expect(defaultValues(card({ kind: "multi", options: [{ value: "a", label: "A", detail: "", default: true }, { value: "b", label: "B", detail: "", default: false }, { value: "c", label: "C", detail: "", default: true }] }))).toEqual(["a", "c"])
    expect(defaultValues(card({ kind: "number", options: [], presets: [{ value: 40, tag: null }, { value: 50.5, tag: "default" }] }))).toEqual(["50.5"])
    expect(defaultValues(card({ kind: "number", options: [], presets: [{ value: 40, tag: null }] }))).toEqual(["40"])
    expect(defaultValues(card({ kind: "number", options: [], presets: [] }))).toEqual([])
    expect(defaultValues(card({ kind: "number", options: [], fields: [{ name: "2030", label: "2030", default: 55 }, { name: "2040", label: "2040", default: 88 }] }))).toEqual(["2030=55", "2040=88"])
    expect(defaultValues(card({ kind: "number", options: [], fields: [{ name: "2030", label: "2030", default: 55 }, { name: "2040", label: "2040", default: null }] }))).toEqual([])
    expect(defaultValues(card({ kind: "confirm" }))).toEqual([])
    expect(defaultValues(card({ kind: "open" }))).toEqual([])
  })


  it("labels an answer by its option, its field or its raw value", () => {
    const part = card({
      kind: "number",
      fields: [{ name: "2030", label: "2030", default: 55 }],
      unit: "%",
    })
    const answer = (values: string[]): AnswerPart => ({ type: "answer", question_id: "c1", key: "x", values })
    expect(answerLabel(part, answer(["all"]))).toBe("All sectors coupled")
    expect(answerLabel(part, answer(["2030=60"]))).toBe("2030: 60 %")
    expect(answerLabel(part, answer(["64"]))).toBe("64 %")
    expect(eyebrow({ key: "topic_card", position: 6, total: 14 })).toBe("6 / 14 · topic card")
    expect(eyebrow({ key: "assumptions", position: null, total: 14 })).toBe("assumptions")
  })
})
