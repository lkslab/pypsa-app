import { describe, expect, it } from "vitest"
import type { AgentMessageResponse, AgentSessionView, MessagePart, MonitorResponse, Resource, WireFrame } from "./client"
import { keys } from "./queries/keys"
import { apply, effectKeys, isAfter, logOrder, merge, type QueryKeys, type ToolEffectContext } from "./session-view"

const row = (id: string, extra: Partial<AgentMessageResponse> = {}): AgentMessageResponse => ({
  id,
  role: "assistant",
  parts: { version: 1, parts: [] },
  parts_seq: "0",
  active: true,
  status: "complete",
  created_at: "2026-01-01T00:00:00Z",
  ...extra,
})
const text = (text: string): MessagePart => ({ type: "text", text })
const call = (id: string, summary = ""): MessagePart => ({ type: "tool-call", id, name: "read", summary })
const monitor = (id: string): MonitorResponse => ({
  id,
  kind: "run",
  name: `run ${id}`,
  started_at: "2026-01-01T00:00:00Z",
  state: "armed",
  subject_id: `subject-${id}`,
})
const view = (messages: AgentMessageResponse[], extra: Partial<AgentSessionView> = {}): AgentSessionView => ({
  id: "s1",
  project_id: "p1",
  name: "Session",
  model: "sonnet",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  seq: "1-0",
  skills: [],
  invoked_skills: [],
  monitors: [],
  messages,
  ...extra,
})

const delta = (message_id: string, delta: string): WireFrame => ({ event: "text-delta", message_id, delta })
const part = (message_id: string, index: number, part: MessagePart): WireFrame => ({ event: "part", message_id, index, part })
const result = (message_id: string, id: string, summary: string): WireFrame => ({
  event: "tool-result",
  message_id,
  id,
  summary,
  touched: [],
})
const message = (message: AgentMessageResponse): WireFrame => ({ event: "message", message })

describe("logOrder and isAfter", () => {
  it("compares the two fields as numbers, not as strings", () => {
    expect(logOrder("10-3")).toEqual([10, 3])
    expect(isAfter("10-0", "9-5")).toBe(true)
    expect(isAfter("9-5", "10-0")).toBe(false)
    expect(isAfter("1-10", "1-9")).toBe(true)
    expect(isAfter("1-9", "1-10")).toBe(false)
  })

  it("reads a bare 0 as 0-0 and treats an equal id as not after", () => {
    expect(logOrder("0")).toEqual([0, 0])
    expect(isAfter("0-1", "0")).toBe(true)
    expect(isAfter("0", "0-0")).toBe(false)
    expect(isAfter("2-2", "2-2")).toBe(false)
  })
})

describe("apply", () => {
  it("ignores a frame at or before its gate, the row's parts_seq or the view's seq, and returns the same object", () => {
    const old = view([row("m1", { parts_seq: "5-0" })], { seq: "5-0" })
    expect(apply(old, delta("m1", "x"), "5-0")).toBe(old)
    expect(apply(old, delta("m1", "x"), "4-9")).toBe(old)
    expect(apply(old, message(row("m2")), "5-0")).toBe(old)
  })

  it("lands a live frame the view's seq has passed but the row's parts_seq has not, and leaves seq where it was", () => {
    const old = view([row("m1", { parts_seq: "3-0" })], { seq: "5-0" })
    const next = apply(old, delta("m1", "x"), "4-0")
    expect(next.seq).toBe("5-0")
    expect(next.messages?.[0]?.parts.parts).toEqual([text("x")])
    expect(next.messages?.[0]?.parts_seq).toBe("4-0")
    expect(apply(old, message(row("m2")), "4-0")).toBe(old)
  })

  it.each<[string, WireFrame]>([
    ["text-delta", delta("m1", "x")],
    ["part", part("m1", 0, text("x"))],
    ["tool-result", result("m1", "c1", "ok")],
  ])("applies a %s frame after the row's parts_seq and drops it at or before", (_, frame) => {
    const old = view([row("m1", { parts_seq: "3-0", parts: { version: 1, parts: [call("c1")] } })], { seq: "2-0" })
    const stale = apply(old, frame, "3-0")
    expect(stale.seq).toBe("3-0")
    expect(stale.messages).toBe(old.messages)
    const next = apply(old, frame, "3-1")
    expect(next.seq).toBe("3-1")
    expect(next.messages?.[0]?.parts_seq).toBe("3-1")
    expect(next.messages?.[0]).not.toBe(old.messages?.[0])
  })

  it("advances seq and nothing else for an unknown message id", () => {
    const old = view([row("m1")])
    const next = apply(old, delta("ghost", "x"), "2-0")
    expect(next.seq).toBe("2-0")
    expect(next.messages).toBe(old.messages)
  })

  it("keeps the identity of every row the frame does not touch", () => {
    const old = view([row("m1"), row("m2"), row("m3")])
    const next = apply(old, delta("m2", "x"), "2-0")
    expect(next.messages?.[0]).toBe(old.messages?.[0])
    expect(next.messages?.[2]).toBe(old.messages?.[2])
    expect(next.messages?.[1]).not.toBe(old.messages?.[1])
  })

  it("extends a trailing text part with a delta or starts one", () => {
    const started = apply(view([row("m1")]), delta("m1", "Hel"), "2-0")
    expect(started.messages?.[0]?.parts.parts).toEqual([text("Hel")])
    const extended = apply(started, delta("m1", "lo"), "2-1")
    expect(extended.messages?.[0]?.parts.parts).toEqual([text("Hello")])
    const afterCall = apply(extended, part("m1", 1, call("c1")), "2-2")
    const restarted = apply(afterCall, delta("m1", "!"), "2-3")
    expect(restarted.messages?.[0]?.parts.parts).toEqual([text("Hello"), call("c1"), text("!")])
  })

  it("sets a part at its index or appends past the end", () => {
    const base = view([row("m1", { parts: { version: 1, parts: [text("a"), text("b")] } })])
    const set = apply(base, part("m1", 1, call("c1")), "2-0")
    expect(set.messages?.[0]?.parts.parts).toEqual([text("a"), call("c1")])
    const appended = apply(set, part("m1", 2, text("c")), "2-1")
    expect(appended.messages?.[0]?.parts.parts).toEqual([text("a"), call("c1"), text("c")])
    const past = apply(appended, part("m1", 9, text("d")), "2-2")
    expect(past.messages?.[0]?.parts.parts).toEqual([text("a"), call("c1"), text("c"), text("d")])
  })

  it("sets the summary of the tool-call part with the result's id", () => {
    const base = view([row("m1", { parts: { version: 1, parts: [call("c1"), text("t"), call("c2")] } })])
    const next = apply(base, result("m1", "c2", "two rows"), "2-0")
    expect(next.messages?.[0]?.parts.parts).toEqual([call("c1"), text("t"), call("c2", "two rows")])
  })

  it("replaces a row by id, keeps the old rating and bumps parts_seq to the frame id", () => {
    const old = view([row("m1", { rating: 1, status: "streaming" }), row("m2")])
    const next = apply(old, message(row("m1", { status: "complete", parts_seq: "0" })), "4-0")
    expect(next.messages).toEqual([row("m1", { rating: 1, status: "complete", parts_seq: "4-0" }), row("m2")])
    expect(next.messages?.[1]).toBe(old.messages?.[1])
    expect(next.seq).toBe("4-0")
  })

  it("takes the frame's rating when no row carries that id yet", () => {
    const next = apply(view([]), message(row("m1", { rating: -1 })), "4-0")
    expect(next.messages?.[0]?.rating).toBe(-1)
  })

  it("removes the row of an inactive message frame and tolerates an absent one", () => {
    const old = view([row("m1"), row("m2")])
    const removed = apply(old, message(row("m1", { active: false })), "4-0")
    expect(removed.messages).toEqual([row("m2")])
    expect(removed.messages?.[0]).toBe(old.messages?.[1])
    const absent = apply(old, message(row("ghost", { active: false })), "4-0")
    expect(absent.messages).toBe(old.messages)
    expect(absent.seq).toBe("4-0")
  })

  it("replaces the shown reply with a new active reply for the same prompt", () => {
    const old = view([row("u1", { role: "user" }), row("m1", { prompt_id: "u1" }), row("m2", { prompt_id: "u2" })])
    const next = apply(old, message(row("m1b", { prompt_id: "u1", status: "streaming" })), "4-0")
    expect(next.messages?.map((m) => m.id)).toEqual(["u1", "m1b", "m2"])
    expect(next.messages?.[1]?.parts_seq).toBe("4-0")
    expect(next.messages?.[0]).toBe(old.messages?.[0])
    expect(next.messages?.[2]).toBe(old.messages?.[2])
  })

  it("does not match rows without a prompt id and appends a user row", () => {
    const old = view([row("m1"), row("u1", { role: "user" })])
    const next = apply(old, message(row("u2", { role: "user" })), "4-0")
    expect(next.messages?.map((m) => m.id)).toEqual(["m1", "u1", "u2"])
    const reply = apply(next, message(row("m2")), "4-1")
    expect(reply.messages?.map((m) => m.id)).toEqual(["m1", "u1", "u2", "m2"])
  })

  it("replaces the monitor list from a monitors frame", () => {
    const old = view([row("m1")], { monitors: [monitor("a")] })
    const next = apply(old, { event: "monitors", monitors: [monitor("b"), monitor("c")] }, "2-0")
    expect(next.monitors).toEqual([monitor("b"), monitor("c")])
    expect(next.messages).toBe(old.messages)
  })

  it("overwrites the session fields from a session frame", () => {
    const old = view([row("m1")])
    const next = apply(
      old,
      { event: "session", name: "Renamed", model: "opus", skills: ["study"], invoked_skills: ["study"], report_id: "r1" },
      "2-0",
    )
    expect(next).toEqual({
      ...old,
      seq: "2-0",
      name: "Renamed",
      model: "opus",
      skills: ["study"],
      invoked_skills: ["study"],
      report_id: "r1",
    })
    expect(next.messages).toBe(old.messages)
  })

  it("advances seq alone for a project frame", () => {
    const old = view([row("m1")])
    const next = apply(old, { event: "project", project_id: "p1", name: "Named" }, "2-0")
    expect(next).toEqual({ ...old, seq: "2-0" })
    expect(next.messages).toBe(old.messages)
  })
})

describe("merge", () => {
  it("returns fresh when there is nothing to merge into", () => {
    const fresh = view([row("m1")])
    expect(merge(undefined, fresh)).toBe(fresh)
  })

  it("takes membership, order, seq, session fields and monitors from the newer view", () => {
    const old = view([row("m1"), row("m2")], { seq: "3-0", name: "Old", monitors: [monitor("a")] })
    const fresh = view([row("m3"), row("m1")], { seq: "4-0", name: "Fresh", monitors: [monitor("b")] })
    const merged = merge(old, fresh)
    expect(merged.messages?.map((m) => m.id)).toEqual(["m3", "m1"])
    expect(merged.seq).toBe("4-0")
    expect(merged.name).toBe("Fresh")
    expect(merged.monitors).toEqual([monitor("b")])
    const stale = merge(fresh, old)
    expect(stale.messages?.map((m) => m.id)).toEqual(["m3", "m1"])
    expect(stale.name).toBe("Fresh")
  })

  it("gives a tie on seq to fresh", () => {
    const old = view([row("m1")], { seq: "3-0", name: "Old" })
    const fresh = view([row("m2")], { seq: "3-0", name: "Fresh" })
    expect(merge(old, fresh)).toEqual(fresh)
  })

  it("takes each row from the copy with the greater parts_seq and ties from fresh", () => {
    const liveOld = row("m1", { parts_seq: "5-0", parts: { version: 1, parts: [text("live")] } })
    const refetched = row("m1", { parts_seq: "4-0", parts: { version: 1, parts: [text("stale")] } })
    const tied = row("m2", { parts_seq: "4-0", status: "complete" })
    const old = view([liveOld, row("m2", { parts_seq: "4-0", status: "streaming" })], { seq: "5-0" })
    const fresh = view([refetched, tied], { seq: "6-0" })
    const merged = merge(old, fresh)
    expect(merged.messages?.[0]).toBe(liveOld)
    expect(merged.messages?.[1]).toEqual(tied)
  })

  it("takes the rating from fresh even when old wins the row", () => {
    const liveOld = row("m1", { parts_seq: "5-0", rating: null, parts: { version: 1, parts: [text("live")] } })
    const rated = row("m1", { parts_seq: "4-0", rating: 1 })
    const merged = merge(view([liveOld], { seq: "5-0" }), view([rated], { seq: "6-0" }))
    expect(merged.messages?.[0]).toEqual({ ...liveOld, rating: 1 })
    const keptOld = merge(view([liveOld], { seq: "7-0" }), view([rated], { seq: "6-0" }))
    expect(keptOld.messages?.[0]).toEqual({ ...liveOld, rating: 1 })
  })

  it("keeps identity for rows and views that did not change", () => {
    const old = view([row("m1"), row("m2")], { seq: "3-0" })
    const same = merge(old, view([row("m1"), row("m2")], { seq: "3-0" }))
    expect(same).toBe(old)
    const fresh = view([row("m1"), row("m2", { status: "streaming" })], { seq: "4-0" })
    const merged = merge(old, fresh)
    expect(merged).not.toBe(old)
    expect(merged.messages?.[0]).toBe(old.messages?.[0])
    expect(merged.messages?.[1]).toEqual(fresh.messages?.[1])
  })

  it.each<[string, WireFrame]>([
    ["text-delta", delta("m1", "x")],
    ["part", part("m1", 0, call("c9"))],
    ["tool-result", result("m1", "c1", "done")],
    ["message replace", message(row("m1", { status: "complete" }))],
    ["message remove", message(row("m1", { active: false }))],
    ["message by prompt", message(row("m1b", { prompt_id: "u1" }))],
    ["message append", message(row("u2", { role: "user" }))],
    ["monitors", { event: "monitors", monitors: [monitor("z")] }],
    ["session", { event: "session", name: "N", model: null, skills: ["study"], invoked_skills: [], report_id: null }],
    ["project", { event: "project", project_id: "p1", name: "P" }],
  ])("merge(old, apply(old, %s)) equals the applied view", (_, frame) => {
    const old = view(
      [
        row("u1", { role: "user", parts_seq: "1-0" }),
        row("m1", {
          prompt_id: "u1",
          rating: 1,
          status: "streaming",
          parts_seq: "2-0",
          parts: { version: 1, parts: [call("c1")] },
        }),
      ],
      { seq: "2-0", monitors: [monitor("a")] },
    )
    const applied = apply(old, frame, "3-0")
    expect(applied).not.toBe(old)
    expect(merge(old, applied)).toEqual(applied)
  })

  it("merge(old, apply(old, delta)) equals the applied view when the view's seq is already past the delta", () => {
    const old = view([row("m1", { parts_seq: "3-0", parts: { version: 1, parts: [call("c1")] } })], { seq: "5-0" })
    const applied = apply(old, delta("m1", "x"), "4-0")
    expect(applied).not.toBe(old)
    expect(merge(old, applied)).toEqual(applied)
  })
})

const full: ToolEffectContext = { sessionId: "s1", projectId: "p1", boundReportId: "r1" }
const bare: ToolEffectContext = { sessionId: "s1" }

describe("effectKeys", () => {
  it("maps each resource to its keys with a project and a bound report", () => {
    const expected = {
      runs: [keys.runs(), keys.adminRuns()],
      session: [keys.agentSession("s1")],
      "project-contents": [keys.projectContents("p1")],
      workflow: [keys.workflowStatus("p1")],
      workdir: [keys.projectWorkdirRoot("p1")],
      networks: [keys.projectNetworks("p1")],
      reports: [keys.report("r1"), keys.reports()],
    } satisfies Record<Resource, QueryKeys>
    for (const [resource, want] of Object.entries(expected) as [Resource, QueryKeys][])
      expect(effectKeys([resource], full), resource).toEqual(want)
  })

  it("drops the project-scoped resources without a project and falls back to the report root", () => {
    expect(effectKeys(["project-contents", "workflow", "workdir", "networks"], bare)).toEqual([])
    expect(effectKeys(["runs", "session"], bare)).toEqual([keys.runs(), keys.adminRuns(), keys.agentSession("s1")])
    expect(effectKeys(["reports"], { ...full, boundReportId: null })).toEqual([keys.reportRoot(), keys.reports()])
  })

  it("invalidates nothing for an empty touched list", () => {
    expect(effectKeys([], full)).toEqual([])
  })

  it("unions the resources' keys, deduplicated by key identity", () => {
    const union = effectKeys(["runs", "session", "runs", "reports", "reports"], full)
    expect(union).toEqual([keys.runs(), keys.adminRuns(), keys.agentSession("s1"), keys.report("r1"), keys.reports()])
  })
})
