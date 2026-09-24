import { describe, expect, it } from "vitest"
import type { RunSummary } from "@/lib/api/client"
import { paneTabs } from "./pane-model"

const EMPTY = { active: null, opened: [], dismissed: [] }

const run = (overrides: Partial<RunSummary> & { id: string }): RunSummary => ({
  status: "COMPLETED",
  kind: "study",
  workflow: "https://github.com/PyPSA/pypsa-eur",
  backend: { id: "b1", name: "local", is_active: true },
  created_at: "2026-01-01T00:00:00Z",
  project_id: "p1",
  effective_role: "editor",
  has_config_snapshot: false,
  monitored: false,
  ...overrides,
})

describe("paneTabs", () => {
  it("keeps every live run", () => {
    const runs = [
      run({ id: "r1", status: "RUNNING" }),
      run({ id: "r2", status: "QUEUED" }),
      run({ id: "r3", status: "COMPLETED" }),
    ]
    expect(paneTabs(runs, EMPTY)).toEqual(["r1", "r2", "r3"])
  })

  it("keeps only the newest finished run per config key", () => {
    const runs = [
      run({ id: "old", configfile: "config/a.yaml", created_at: "2026-01-01T00:00:00Z" }),
      run({ id: "new", configfile: "config/a.yaml", created_at: "2026-01-02T00:00:00Z" }),
      run({ id: "other", configfile: "config/b.yaml", created_at: "2026-01-01T00:00:00Z" }),
    ]
    expect(paneTabs(runs, EMPTY)).toEqual(["new", "other"])
  })

  it("falls back to workflow as the config key when configfile is absent", () => {
    const runs = [
      run({ id: "old", configfile: null, workflow: "https://x/a", created_at: "2026-01-01T00:00:00Z" }),
      run({ id: "new", configfile: null, workflow: "https://x/a", created_at: "2026-01-02T00:00:00Z" }),
    ]
    expect(paneTabs(runs, EMPTY)).toEqual(["new"])
  })

  it("honours opened, adding a run the newest-per-config rule would drop", () => {
    const runs = [
      run({ id: "old", configfile: "config/a.yaml", created_at: "2026-01-01T00:00:00Z" }),
      run({ id: "new", configfile: "config/a.yaml", created_at: "2026-01-02T00:00:00Z" }),
    ]
    expect(paneTabs(runs, { active: "old", opened: ["old"], dismissed: [] })).toEqual(["new", "old"])
  })

  it("honours dismissed, removing a terminal run that would otherwise show", () => {
    const runs = [run({ id: "r1", configfile: "config/a.yaml" })]
    expect(paneTabs(runs, { active: null, opened: [], dismissed: ["r1"] })).toEqual([])
  })

  it("ignores dismissing a live run: it stays in the tab list", () => {
    const runs = [run({ id: "r1", status: "RUNNING" })]
    expect(paneTabs(runs, { active: null, opened: [], dismissed: ["r1"] })).toEqual(["r1"])
  })

  it("keeps an opened id missing from the run list", () => {
    const runs = [run({ id: "r1", status: "RUNNING" })]
    expect(paneTabs(runs, { active: "ghost", opened: ["ghost"], dismissed: [] })).toEqual(["r1", "ghost"])
  })

  it("orders live runs first, newest first, then the rest newest first", () => {
    const runs = [
      run({ id: "old-live", status: "RUNNING", created_at: "2026-01-01T00:00:00Z" }),
      run({ id: "new-live", status: "QUEUED", created_at: "2026-01-02T00:00:00Z" }),
      run({ id: "old-done", configfile: "config/a.yaml", created_at: "2026-01-01T00:00:00Z" }),
      run({ id: "new-done", configfile: "config/b.yaml", created_at: "2026-01-03T00:00:00Z" }),
    ]
    expect(paneTabs(runs, EMPTY)).toEqual(["new-live", "old-live", "new-done", "old-done"])
  })

  it("returns nothing for an empty project with no opened tabs", () => {
    expect(paneTabs([], EMPTY)).toEqual([])
  })
})
