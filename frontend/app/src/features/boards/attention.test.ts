/** `revealChartRef` opens the scope's tab in the background and flags the board's section. */
import { beforeEach, describe, expect, it } from "vitest"
import type { ChartRefPart } from "@/lib/api/types"
import { useTabStore } from "@/workspace"
import { resetAttention, useAttention } from "@/workspace/attention"
import { revealChartRef } from "./attention"

const part = (kind: "network" | "run" | "compare", id: string): ChartRefPart => ({
  type: "chart-ref",
  project_id: "p1",
  scope_kind: kind,
  scope_id: id,
  entry_id: "e1",
  title: "T",
  gist: "",
})

beforeEach(() => {
  resetAttention()
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.getState().setActiveProject("p1")
})

describe("revealChartRef", () => {
  it("opens a run tab in the background and flags inputs", () => {
    revealChartRef(part("run", "r1"))
    const entries = useTabStore.getState().projects.p1.groups.flatMap((g) => g.entries)
    expect(entries.map((e) => e.key)).toEqual(["run:r1"])
    expect(useAttention.getState().unseen["run:r1"]).toEqual(["inputs"])
  })

  it("opens the run tab for a compare ref and flags compare", () => {
    revealChartRef(part("compare", "r1"))
    expect(useAttention.getState().unseen["run:r1"]).toEqual(["compare"])
  })

  it("opens a network tab in the background and flags results", () => {
    revealChartRef(part("network", "n.record"))
    expect(useAttention.getState().unseen["network:n.record"]).toEqual(["results"])
  })
})
