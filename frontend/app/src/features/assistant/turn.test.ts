/** toTurnView's error line: the live stream's while this page saw the turn fail, else the stored one. */
import { describe, expect, it } from "vitest"
import type { AgentMessageResponse } from "@/lib/api/client"
import { toTurnView } from "./turn"

const FAILED: AgentMessageResponse = {
  id: "m1",
  role: "assistant",
  parts: { version: 1, parts: [], error: "The provider returned 400 for gpt-5.4: not supported" },
  status: "error",
  created_at: "2026-09-26T21:45:45Z",
}

describe("toTurnView error", () => {
  it("falls back to the error stored with the message", () => {
    expect(toTurnView(FAILED, "s1").error).toBe("The provider returned 400 for gpt-5.4: not supported")
  })

  it("prefers the live stream's line", () => {
    const failure = { error: "live line", configError: false }
    expect(toTurnView(FAILED, "s1", failure).error).toBe("live line")
  })

  it("has no error for a message without one", () => {
    const ok = { ...FAILED, status: "complete" as const, parts: { version: 1 as const, parts: [] } }
    expect(toTurnView(ok, "s1").error).toBeUndefined()
  })
})
