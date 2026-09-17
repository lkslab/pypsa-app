import { describe, expect, it } from "vitest"
import type { ProjectContentsResponse } from "@/lib/api/client"
import { memberOf, projectPath } from "./open"

const contents = (over: Partial<ProjectContentsResponse> = {}): ProjectContentsResponse => ({
  networks: [],
  reports: [],
  runs: [],
  sessions: [],
  ...over,
})

describe("memberOf", () => {
  it("says true for a run the project holds", () => {
    expect(memberOf(contents({ runs: [{ id: "r1" } as ProjectContentsResponse["runs"][number]] }), { kind: "run", runId: "r1" })).toBe(
      true,
    )
  })

  it("says false for a run the project does not hold", () => {
    expect(memberOf(contents({ runs: [] }), { kind: "run", runId: "r1" })).toBe(false)
  })

  it("is undefined without contents", () => {
    expect(memberOf(undefined, { kind: "run", runId: "r1" })).toBeUndefined()
  })
})

describe("projectPath", () => {
  it("addresses a run inside the project", () => {
    expect(projectPath("p1", { kind: "run", runId: "r1" })).toBe("/projects/p1/runs/r1")
  })
})
