import { describe, expect, it } from "vitest"
import type { AgentTurnStatus } from "@/lib/api/agent-stream"
import type { AgentMessageResponse } from "@/lib/api/client"
import { liveStatus, toTurnView } from "./turn"

const message = (status: AgentMessageResponse["status"]): AgentMessageResponse => ({
  id: "m1",
  role: "assistant",
  parts: { version: 1, parts: [] },
  parts_seq: "0",
  active: true,
  status,
  created_at: "2026-08-17T09:30:00Z",
})

describe("toTurnView", () => {
  it("shows a queued reply as live, like a streaming one", () => {
    expect(toTurnView(message("queued"), "s1").status).toBe("streaming")
    expect(toTurnView(message("streaming"), "s1").status).toBe("streaming")
  })

  it("shows an open reply the live stream failed as failed, queued or streaming", () => {
    const failure = { error: "boom", configError: false }
    expect(toTurnView(message("queued"), "s1", failure).status).toBe("error")
    expect(toTurnView(message("streaming"), "s1", failure).status).toBe("error")
  })

  it("leaves a settled reply's status alone, failure or not", () => {
    const failure = { error: "boom", configError: false }
    expect(toTurnView(message("complete"), "s1", failure).status).toBe("complete")
    expect(toTurnView(message("interrupted"), "s1").status).toBe("interrupted")
  })
})

describe("liveStatus", () => {
  it("shows a stream that has not settled as streaming", () => {
    expect(liveStatus("idle")).toBe("streaming")
    expect(liveStatus("streaming")).toBe("streaming")
  })

  it.each<AgentTurnStatus>(["complete", "error", "cancelled", "interrupted"])("passes the %s outcome through", (outcome) => {
    expect(liveStatus(outcome)).toBe(outcome)
  })
})
