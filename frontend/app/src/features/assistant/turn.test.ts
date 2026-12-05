import { describe, expect, it } from "vitest"
import type { AgentMessageResponse, MessageFailure } from "@/lib/api/types"
import { isSettingsRefusal, liveReply, messageActions, toTurnView, turnViewOf } from "./turn"

const message = (
  status: AgentMessageResponse["status"],
  extra: Partial<AgentMessageResponse> = {},
): AgentMessageResponse => ({
  id: "m1",
  role: "assistant",
  parts: { version: 1, parts: [] },
  parts_seq: "0",
  active: true,
  status,
  created_at: "2026-08-17T09:30:00Z",
  ...extra,
})

const provider = (status: number | null): MessageFailure => ({
  kind: "provider",
  message: "refused",
  status,
})

describe("toTurnView", () => {
  it("shows a queued reply as live, like a streaming one", () => {
    expect(toTurnView(message("queued"), "s1").status).toBe("streaming")
    expect(toTurnView(message("streaming"), "s1").status).toBe("streaming")
  })

  it("passes a settled status through", () => {
    expect(toTurnView(message("complete"), "s1").status).toBe("complete")
    expect(toTurnView(message("interrupted"), "s1").status).toBe("interrupted")
  })

  it("reads the error text and the refusal off the failure", () => {
    const view = toTurnView(message("error", { failure: provider(401) }), "s1")
    expect(view.error).toBe("refused")
    expect(view.configError).toBe(true)
    expect(
      toTurnView(
        message("error", { failure: { kind: "timeout", message: "Turn timed out" } }),
        "s1",
      ),
    ).toMatchObject({
      error: "Turn timed out",
      configError: false,
    })
    expect(toTurnView(message("complete"), "s1").error).toBeUndefined()
  })

  it("folds the token counts into usage, and leaves it null without them", () => {
    expect(
      toTurnView(message("complete", { input_tokens: 10, output_tokens: 5 }), "s1").usage,
    ).toEqual({
      input_tokens: 10,
      output_tokens: 5,
      cache_read_tokens: 0,
      cache_write_tokens: 0,
    })
    expect(toTurnView(message("complete"), "s1").usage).toBeNull()
  })
})

describe("isSettingsRefusal", () => {
  it.each([401, 403, 404])("is true for a provider %s", (status) => {
    expect(isSettingsRefusal(provider(status))).toBe(true)
  })

  it.each([400, 422, 429, 503, null])("is false for a provider %s", (status) => {
    expect(isSettingsRefusal(provider(status))).toBe(false)
  })

  it("is false for a timeout and for no failure", () => {
    expect(isSettingsRefusal({ kind: "timeout", message: "Turn timed out", status: 400 })).toBe(
      false,
    )
    expect(isSettingsRefusal(null)).toBe(false)
    expect(isSettingsRefusal(undefined)).toBe(false)
  })
})

describe("liveReply", () => {
  it("finds the last open assistant row, queued or streaming", () => {
    const queued = message("queued", { id: "a2" })
    expect(liveReply([message("complete", { id: "a1" }), queued])).toBe(queued)
    expect(
      liveReply([message("streaming", { id: "a1" }), message("complete", { id: "a2" })])?.id,
    ).toBe("a1")
  })

  it("ignores user rows and settled replies", () => {
    expect(
      liveReply([message("streaming", { id: "u1", role: "user" }), message("error", { id: "a1" })]),
    ).toBeUndefined()
    expect(liveReply([])).toBeUndefined()
  })
})

describe("turnViewOf", () => {
  it("hands the same view back for the same message object", () => {
    const row = message("complete")
    const view = turnViewOf(row, "s1")
    expect(turnViewOf(row, "s1")).toBe(view)
    expect(view).toEqual(toTurnView(row, "s1"))
  })

  it("builds a fresh view for a replaced row", () => {
    const row = message("complete")
    const view = turnViewOf(row, "s1")
    expect(turnViewOf({ ...row }, "s1")).not.toBe(view)
  })
})

describe("budget refusals", () => {
  const budget: MessageFailure = { kind: "budget", message: "Out of credit", status: null }

  it("flags the budget kind and carries the turn's cost", () => {
    const view = toTurnView(message("error", { failure: budget, cost: 120_000 }), "s1")
    expect(view.budgetRefusal).toBe(true)
    expect(view.cost).toBe(120_000)
    expect(toTurnView(message("error", { failure: provider(500) }), "s1").budgetRefusal).toBe(false)
    expect(toTurnView(message("complete"), "s1").cost).toBeNull()
  })

  it("offers no regenerate for a budget refusal", () => {
    const row = message("error", { failure: budget })
    expect(messageActions(row, 1, 1, { busy: false, live: false }).regenerate).toBe(false)
  })
})

describe("messageActions", () => {
  const idle = { busy: false, live: false }
  const versioned = { version_index: 1, version_count: 2 }

  it.each([
    [
      "a complete last reply",
      message("complete"),
      1,
      idle,
      { regenerate: true, setVersion: false },
    ],
    ["an error last reply", message("error"), 1, idle, { regenerate: true, setVersion: false }],
    [
      "an interrupted last reply",
      message("interrupted"),
      1,
      idle,
      { regenerate: true, setVersion: false },
    ],
    [
      "a cancelled last reply",
      message("cancelled"),
      1,
      idle,
      { regenerate: true, setVersion: false },
    ],
    ["a queued last row", message("queued"), 1, idle, { regenerate: false, setVersion: false }],
    [
      "a streaming last row",
      message("streaming"),
      1,
      idle,
      { regenerate: false, setVersion: false },
    ],
    [
      "a user last row",
      message("complete", { role: "user" }),
      1,
      idle,
      { regenerate: false, setVersion: false },
    ],
    [
      "a non-last reply",
      message("complete", versioned),
      0,
      idle,
      { regenerate: false, setVersion: false },
    ],
    [
      "a settings refusal",
      message("error", { failure: provider(401) }),
      1,
      idle,
      { regenerate: false, setVersion: false },
    ],
    [
      "a provider 5xx",
      message("error", { failure: provider(503) }),
      1,
      idle,
      { regenerate: true, setVersion: false },
    ],
    [
      "a pending request",
      message("complete", versioned),
      1,
      { busy: true, live: false },
      { regenerate: false, setVersion: true },
    ],
    [
      "a live reply",
      message("complete", versioned),
      1,
      { busy: false, live: true },
      { regenerate: false, setVersion: false },
    ],
    [
      "a reply without versions",
      message("complete", { version_count: null }),
      1,
      idle,
      { regenerate: true, setVersion: false },
    ],
    [
      "a reply with versions",
      message("complete", versioned),
      1,
      idle,
      { regenerate: true, setVersion: true },
    ],
  ])("%s", (_, row, index, flags, expected) => {
    expect(messageActions(row, index, 1, flags)).toEqual(expected)
  })
})
