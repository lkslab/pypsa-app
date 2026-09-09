import { describe, expect, it } from "vitest"
import type { AgentMessageResponse } from "@/lib/api/client"
import { callSummary, sessionContext, toolTone } from "./context"

type Part = NonNullable<AgentMessageResponse["parts"]["parts"]>[number]

const call = (name: string, args: Record<string, unknown>): Part => ({
  type: "tool-call",
  id: `${name}-${JSON.stringify(args)}`,
  name,
  args,
  summary: "",
})

const message = (parts: Part[], role: "user" | "assistant" = "assistant"): AgentMessageResponse => ({
  id: "m",
  role,
  parts: { version: 1, parts },
  status: "complete",
  created_at: "2026-09-08T10:00:00Z",
})

describe("sessionContext", () => {
  it("lists workdir files in first-touched order with read and write counts", () => {
    const ctx = sessionContext([
      message([call("read_file", { path: "config/config.yaml" }), call("read_file", { path: "Snakefile" })]),
      message([
        call("edit_file", {
          path: "config/config.yaml",
          old_string: "a",
          new_string: "b",
        }),
      ]),
      message([
        call("write_file", { path: "notes.md", content: "x" }),
        call("read_file", { path: "config/config.yaml" }),
      ]),
    ])
    expect(ctx.files).toEqual([
      { path: "config/config.yaml", kind: "workdir", reads: 2, writes: 1, calls: [1, 3, 5] },
      { path: "Snakefile", kind: "workdir", reads: 1, writes: 0, calls: [2] },
      { path: "notes.md", kind: "workdir", reads: 0, writes: 1, calls: [4] },
    ])
    expect(ctx.calls.map((c) => [c.ordinal, c.name, c.summary])).toEqual([
      [1, "read_file", "config/config.yaml"],
      [2, "read_file", "Snakefile"],
      [3, "edit_file", "config/config.yaml"],
      [4, "write_file", "notes.md"],
      [5, "read_file", "config/config.yaml"],
    ])
    expect(ctx.calls[2].target?.path).toBe("config/config.yaml")
  })

  it("keeps session artifacts apart from workdir files", () => {
    const ctx = sessionContext([
      message([
        call("read_artifact", { name: "report.md" }),
        call("write_artifact", { name: "report.md", content: "#" }),
      ]),
    ])
    expect(ctx.files).toEqual([{ path: "report.md", kind: "artifact", reads: 1, writes: 1, calls: [1, 2] }])
  })

  it("lists shell, python and snakemake calls by their command, with no file to point at", () => {
    const ctx = sessionContext([
      message([
        call("run_shell", { command: "git status --short && echo ---\ngit log" }),
        call("run_python", { script: "print(1)" }),
      ]),
      message([call("snakemake", { targets: "all", execute: false })]),
    ])
    expect(ctx.files).toEqual([])
    expect(ctx.calls.map((c) => [c.name, c.summary, c.target])).toEqual([
      ["run_shell", "git status --short && echo ---", undefined],
      ["run_python", "print(1)", undefined],
      ["snakemake", "all", undefined],
    ])
  })

  it("colours calls by tool family and cuts a long command to one line", () => {
    expect(toolTone("get_topic_card")).toBe(toolTone("list_topics"))
    expect(toolTone("run_shell")).not.toBe(toolTone("read_file"))
    expect(toolTone("something_new")).toBe("chart-4")
    expect(callSummary("run_shell", { command: `${"x".repeat(200)}\nmore` })).toHaveLength(120)
    expect(callSummary("query_policy", { country: "de", table: "targets", year: 2030 })).toBe("policy/DE/targets?year=2030")
  })

  it("lists the knowledge documents the retrieval tools read, the model defaulted", () => {
    const ctx = sessionContext([
      message([
        call("list_topics", {}),
        call("get_topic_card", { model: "pypsa-eur", topic_id: "capacity-expansion" }),
        call("get_recipe", { model: "pypsa-earth", book: "demand", recipe_id: "load" }),
        call("get_method", { method_id: "compare" }),
        call("get_data_quality", { country: "de" }),
      ]),
      message([call("get_topic_card", { topic_id: "capacity-expansion" })]),
    ])
    expect(ctx.files).toEqual([
      { path: "pypsa-eur/topics", kind: "knowledge", reads: 1, writes: 0, calls: [1] },
      { path: "pypsa-eur/topics/capacity-expansion", kind: "knowledge", reads: 2, writes: 0, calls: [2, 6] },
      { path: "pypsa-earth/recipes/demand/load", kind: "knowledge", reads: 1, writes: 0, calls: [3] },
      { path: "pypsa-eur/methods/compare", kind: "knowledge", reads: 1, writes: 0, calls: [4] },
      { path: "pypsa-eur/data-quality/DE", kind: "knowledge", reads: 1, writes: 0, calls: [5] },
    ])
  })

  it("keeps a policy table's filters as the document's query", () => {
    const ctx = sessionContext([
      message([
        call("get_policy_coverage", { country: "de" }),
        call("query_policy", { country: "DE", table: "targets", year: 2030, technology: "wind offshore" }),
        call("query_policy", { country: "DE", table: "targets", year: 2030, technology: "wind offshore" }),
        call("query_policy", { country: "DE", table: "targets" }),
        call("query_policy", { country: "DE" }),
      ]),
    ])
    expect(ctx.files).toEqual([
      { path: "policy/DE/coverage", kind: "knowledge", reads: 1, writes: 0, calls: [1] },
      {
        path: "policy/DE/targets",
        kind: "knowledge",
        reads: 2,
        writes: 0,
        query: "year=2030&technology=wind+offshore",
        calls: [2, 3],
      },
      { path: "policy/DE/targets", kind: "knowledge", reads: 1, writes: 0, calls: [4] },
    ])
  })
})
