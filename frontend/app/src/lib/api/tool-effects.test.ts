import { describe, expect, it } from "vitest"
import type { Resource } from "./client"
import { keys } from "./queries/keys"
import { effectKeys, resourceKeys, type ToolEffectContext } from "./tool-effects"

const full: ToolEffectContext = { sessionId: "s1", projectId: "p1" }
const bare: ToolEffectContext = { sessionId: "s1" }

describe("effectKeys", () => {
  it("maps each resource to its keys with a project", () => {
    const expected: Record<Resource, (readonly unknown[])[]> = {
      runs: [keys.runs(), keys.adminRuns(), keys.plannedRun("p1")],
      session: [keys.agentSession("s1")],
      "project-contents": [keys.projectContents("p1")],
      workflow: [keys.workflowStatus("p1")],
      workdir: [keys.projectWorkdirRoot("p1")],
      networks: [keys.projectNetworks("p1")],
      reports: [keys.reportRoot(), keys.reports()],
      boards: [keys.projectBoards("p1")],
    }
    for (const resource of Object.keys(resourceKeys) as Resource[])
      expect(effectKeys([resource], full), resource).toEqual(expected[resource])
  })

  it("drops the project-scoped resources without a project and keeps the report root", () => {
    expect(effectKeys(["project-contents", "workflow", "workdir", "networks", "boards"], bare)).toEqual([])
    expect(effectKeys(["runs", "session"], bare)).toEqual([keys.runs(), keys.adminRuns(), keys.agentSession("s1")])
    expect(effectKeys(["reports"], bare)).toEqual([keys.reportRoot(), keys.reports()])
  })

  it("invalidates nothing for an empty touched list", () => {
    expect(effectKeys([], full)).toEqual([])
  })

  it("unions the resources' keys, deduplicated by key identity", () => {
    const union = effectKeys(["runs", "session", "runs", "reports", "reports"], full)
    expect(union).toEqual([
      keys.runs(),
      keys.adminRuns(),
      keys.plannedRun("p1"),
      keys.agentSession("s1"),
      keys.reportRoot(),
      keys.reports(),
    ])
  })

  it("stales every board and ledger of the project on a boards effect", () => {
    const [key] = effectKeys(["boards"], full)
    expect(keys.board("p1", { kind: "network", id: "results/networks/base.record" }).slice(0, key.length)).toEqual(key)
    expect(keys.ledger("p1", { kind: "network", id: "results/networks/base.record" }).slice(0, key.length)).toEqual(key)
  })
})
