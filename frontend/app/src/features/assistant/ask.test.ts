import { describe, expect, it } from "vitest"
import type { Question } from "@/lib/api/types"
import {
  answeredValues,
  batchStates,
  freeText,
  isPicked,
  openBatch,
  questionIndex,
  seedPicks,
  toAnswers,
  withFreeText,
} from "./ask"
import {
  answerMessage,
  askMessage,
  assistantMessage,
  choiceCard as choice,
  numberCard as number,
  textCard as text,
  threeCardBatch,
  userMessage,
} from "./chat-pane.test.fixtures"

type Choice = Extract<Question, { kind: "choice" }>
type NumberQ = Extract<Question, { kind: "number" }>

const answer = (question_id: string, values: string[]) => ({
  question_id,
  key: question_id,
  values,
  other: false,
})

const otherBatch: Question[] = [{ ...choice, id: "q4" }]

const choiceQ = (multiple: boolean): Choice => ({
  ...choice,
  id: "c",
  multiple,
  options: [
    { value: "a", label: "A", detail: null, default: true },
    { value: "b", label: "B", detail: null, default: false },
    { value: "c", label: "C", detail: null, default: true },
  ],
})

const numberQ = (fields: { name: string; default: number | null }[] | undefined): NumberQ => ({
  ...number,
  id: "n",
  fields: fields?.map((f) => ({ ...f, label: f.name })),
})

describe("batchStates", () => {
  it("marks the last complete batch live and earlier ones stale", () => {
    const messages = [
      askMessage(otherBatch, { id: "a1" }),
      userMessage("hi", { id: "u1" }),
      askMessage(threeCardBatch, { id: "a2" }),
    ]
    const states = batchStates(messages)
    expect(states.get("a1")).toBe("stale")
    expect(states.get("a2")).toBe("live")
  })

  it("marks a batch with any question answered as answered", () => {
    const messages = [
      askMessage(threeCardBatch, { id: "a1" }),
      answerMessage([answer("q2", ["y2030=1"])], undefined, { id: "u1" }),
    ]
    expect(batchStates(messages).get("a1")).toBe("answered")
  })

  it("does not count answer parts in assistant messages", () => {
    const messages = [
      askMessage(threeCardBatch, { id: "a1" }),
      assistantMessage({
        id: "a2",
        parts: {
          version: 1,
          parts: [{ type: "answer", ...answer("q1", ["eu"]) }],
        },
      }),
    ]
    expect(batchStates(messages).get("a1")).toBe("stale")
  })

  it.each(["queued", "streaming"] as const)("marks a %s batch drawn", (status) => {
    expect(batchStates([askMessage(threeCardBatch, { id: "a1", status })]).get("a1")).toBe("drawn")
  })

  it("keeps the last complete batch stale while another assistant message is open", () => {
    const messages = [
      assistantMessage({ id: "a0", status: "streaming" }),
      askMessage(threeCardBatch, { id: "a1" }),
    ]
    expect(batchStates(messages).get("a1")).toBe("stale")
  })

  it("keeps a batch stale when a later assistant message follows it", () => {
    const messages = [askMessage(threeCardBatch, { id: "a1" }), assistantMessage({ id: "a2" })]
    expect(batchStates(messages).get("a1")).toBe("stale")
  })

  it("gives no entry to messages without an ask part", () => {
    const states = batchStates([userMessage("hi", { id: "u1" }), assistantMessage({ id: "a1" })])
    expect(states.size).toBe(0)
  })
})

describe("openBatch", () => {
  it("returns the live message's id and questions", () => {
    const messages = [
      askMessage(otherBatch, { id: "a1" }),
      askMessage(threeCardBatch, { id: "a2" }),
    ]
    expect(openBatch(messages, batchStates(messages))).toEqual({
      id: "a2",
      questions: threeCardBatch,
    })
  })

  it("returns undefined when nothing is live", () => {
    const messages = [askMessage(threeCardBatch, { id: "a1", status: "streaming" })]
    expect(openBatch(messages, batchStates(messages))).toBeUndefined()
  })
})

describe("questionIndex and answeredValues", () => {
  it("index questions across every assistant message", () => {
    const index = questionIndex([
      askMessage(otherBatch, { id: "a1" }),
      askMessage(threeCardBatch, { id: "a2" }),
    ])
    expect([...index.keys()].sort()).toEqual(["q1", "q2", "q3", "q4"])
    expect(index.get("q4")).toEqual(otherBatch[0])
  })

  it("index answers across user messages, the later one winning", () => {
    const values = answeredValues([
      answerMessage([answer("q1", ["eu"])], undefined, { id: "u1" }),
      answerMessage([answer("q1", ["de"]), answer("q2", ["y2030=1"])], undefined, { id: "u2" }),
    ])
    expect(values.get("q1")).toEqual(["de"])
    expect(values.get("q2")).toEqual(["y2030=1"])
  })
})

describe("seedPicks", () => {
  it("keeps the first default of a single choice", () => {
    expect(seedPicks([choiceQ(false)]).c).toEqual({
      values: ["a"],
      touched: false,
    })
  })

  it("keeps every default of a multiple choice", () => {
    expect(seedPicks([choiceQ(true)]).c).toEqual({
      values: ["a", "c"],
      touched: false,
    })
  })

  it("seeds a number whose fields all have defaults", () => {
    const q = numberQ([
      { name: "x", default: 1 },
      { name: "y", default: 2.5 },
    ])
    expect(seedPicks([q]).n).toEqual({
      values: ["x=1", "y=2.5"],
      touched: false,
    })
  })

  it("seeds a number with a field lacking a default as empty", () => {
    const q = numberQ([
      { name: "x", default: 1 },
      { name: "y", default: null },
    ])
    expect(seedPicks([q]).n).toEqual({ values: [], touched: false })
  })

  it("gives a text question no pick", () => {
    expect(seedPicks([text])).toEqual({})
  })
})

describe("isPicked", () => {
  it("needs at least one value for a choice", () => {
    expect(isPicked(choice, { values: [], touched: true })).toBe(false)
    expect(isPicked(choice, { values: ["eu"], touched: true })).toBe(true)
    expect(isPicked(choice, undefined)).toBe(false)
  })

  it("counts Other text as picked for a choice, blank text not", () => {
    expect(isPicked(choice, { values: ["my own"], touched: true })).toBe(true)
    expect(isPicked(choice, { values: ["  "], touched: true })).toBe(false)
  })

  it("needs one value per field for a number", () => {
    expect(isPicked(number, { values: ["y2030=1"], touched: true })).toBe(false)
    expect(isPicked(number, { values: ["y2030=1", "y2040=2"], touched: true })).toBe(true)
  })

  it("needs one value for a number without fields", () => {
    expect(isPicked(numberQ(undefined), { values: ["3"], touched: true })).toBe(true)
    expect(isPicked(numberQ(undefined), { values: [], touched: true })).toBe(false)
  })

  it("picks a text question with typed text, whitespace does not", () => {
    expect(isPicked(text, { values: ["anything"], touched: true })).toBe(true)
    expect(isPicked(text, { values: ["Add storage"], touched: true })).toBe(true)
    expect(isPicked(text, { values: ["   "], touched: true })).toBe(false)
    expect(isPicked(text, { values: [], touched: true })).toBe(false)
    expect(isPicked(text, undefined)).toBe(false)
  })
})

describe("freeText", () => {
  it("returns the value that is not an option", () => {
    expect(freeText(choiceQ(true), ["a", "mine"])).toBe("mine")
    expect(freeText(choiceQ(true), ["a"])).toBe("")
    expect(freeText(choiceQ(false), [])).toBe("")
  })

  it("treats a reading as offered, typed text as free", () => {
    expect(freeText(text, ["Add storage"])).toBe("")
    expect(freeText(text, ["typed"])).toBe("typed")
  })
})

describe("withFreeText", () => {
  it("replaces the pick on a single choice", () => {
    expect(withFreeText(choiceQ(false), ["a"], "mine")).toEqual(["mine"])
  })

  it("adds one free string to a multiple choice and replaces it later", () => {
    const once = withFreeText(choiceQ(true), ["a", "b"], "mine")
    expect(once).toEqual(["a", "b", "mine"])
    expect(withFreeText(choiceQ(true), once, "other")).toEqual(["a", "b", "other"])
  })

  it("removes the free value on empty text", () => {
    expect(withFreeText(choiceQ(true), ["a", "mine"], "")).toEqual(["a"])
    expect(withFreeText(choiceQ(false), ["mine"], "")).toEqual([])
    expect(withFreeText(text, ["typed"], "")).toEqual([])
  })

  it("makes a text question's value the text", () => {
    expect(withFreeText(text, ["Add storage"], "typed")).toEqual(["typed"])
  })
})

describe("toAnswers", () => {
  const questions = [choice, number, text]
  const picks = {
    q1: { values: ["eu"], touched: false },
    q2: { values: ["y2030=1", "y2040=2"], touched: true },
    q3: { values: ["  hi  "], touched: true },
  }

  it("answers every question in batch order, trimmed, empty when unpicked", () => {
    expect(
      toAnswers(questions, { ...picks, q3: { values: [" "], touched: true } }, { ownOnly: false }),
    ).toEqual([
      { question_id: "q1", values: ["eu"] },
      { question_id: "q2", values: ["y2030=1", "y2040=2"] },
      { question_id: "q3", values: [] },
    ])
    expect(toAnswers(questions, picks, { ownOnly: false })[2]).toEqual({
      question_id: "q3",
      values: ["hi"],
    })
  })

  it("keeps only touched, picked answers with ownOnly", () => {
    expect(toAnswers(questions, picks, { ownOnly: true })).toEqual([
      { question_id: "q2", values: ["y2030=1", "y2040=2"] },
      { question_id: "q3", values: ["hi"] },
    ])
  })
})
