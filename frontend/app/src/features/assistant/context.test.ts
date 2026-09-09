import { describe, expect, it } from "vitest"
import type { AgentMessageResponse } from "@/lib/api/client"
import { sessionContext } from "./context"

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
      { path: "config/config.yaml", kind: "workdir", reads: 2, writes: 1 },
      { path: "Snakefile", kind: "workdir", reads: 1, writes: 0 },
      { path: "notes.md", kind: "workdir", reads: 0, writes: 1 },
    ])
    expect(ctx.opaqueCalls).toBe(0)
  })

  it("keeps session artifacts apart from workdir files", () => {
    const ctx = sessionContext([
      message([
        call("read_artifact", { name: "report.md" }),
        call("write_artifact", { name: "report.md", content: "#" }),
      ]),
    ])
    expect(ctx.files).toEqual([{ path: "report.md", kind: "artifact", reads: 1, writes: 1 }])
  })

  it("counts shell, python and snakemake calls instead of guessing their reads", () => {
    const ctx = sessionContext([
      message([call("run_shell", { command: "cat Snakefile" }), call("run_python", { script: "print(1)" })]),
      message([call("snakemake", { targets: "all" })]),
    ])
    expect(ctx.files).toEqual([])
    expect(ctx.opaqueCalls).toBe(3)
  })

  it("ignores tools without a path, blank paths, and non-tool parts", () => {
    const ctx = sessionContext([
      message([{ type: "text", text: "hi" }], "user"),
      message([call("list_networks", {}), call("read_file", { path: "  " }), call("save_report", { name: "r" })]),
    ])
    expect(ctx.files).toEqual([])
    expect(ctx.opaqueCalls).toBe(0)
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
      { path: "pypsa-eur/topics", kind: "knowledge", reads: 1, writes: 0 },
      { path: "pypsa-eur/topics/capacity-expansion", kind: "knowledge", reads: 2, writes: 0 },
      { path: "pypsa-earth/recipes/demand/load", kind: "knowledge", reads: 1, writes: 0 },
      { path: "pypsa-eur/methods/compare", kind: "knowledge", reads: 1, writes: 0 },
      { path: "pypsa-eur/data-quality/DE", kind: "knowledge", reads: 1, writes: 0 },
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
      { path: "policy/DE/coverage", kind: "knowledge", reads: 1, writes: 0 },
      { path: "policy/DE/targets", kind: "knowledge", reads: 2, writes: 0, query: "year=2030&technology=wind+offshore" },
      { path: "policy/DE/targets", kind: "knowledge", reads: 1, writes: 0 },
    ])
  })
})
