import { describe, expect, it } from "vitest"
import type { AgentMessageResponse } from "@/lib/api/client"
import {
  callSummary,
  dispatchedAgent,
  isFindingCall,
  knowledgeTitle,
  resultText,
  sessionContext,
  subagentLabel,
  toolTone,
} from "./context"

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
    expect(toolTone("get_carrier")).toBe(toolTone("list_topics"))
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
        // A pre-rename session: the stored call still reads its old shelf.
        call("get_recipe", { model: "pypsa-earth", book: "demand", recipe_id: "load" }),
        call("list_carriers", {}),
        call("get_carrier", { carrier_id: "wind" }),
        call("get_carrier", { model: "pypsa-earth", book: "demand", carrier_id: "load" }),
        call("get_method", { method_id: "compare" }),
        call("get_data_quality", { country: "de" }),
      ]),
      message([call("get_topic_card", { topic_id: "capacity-expansion" })]),
    ])
    expect(ctx.files).toEqual([
      { path: "topics", kind: "knowledge", reads: 1, writes: 0, calls: [1] },
      { path: "topics/capacity-expansion", kind: "knowledge", reads: 2, writes: 0, calls: [2, 9] },
      { path: "recipes/demand/load", kind: "knowledge", reads: 1, writes: 0, calls: [3] },
      { path: "carriers", kind: "knowledge", reads: 1, writes: 0, calls: [4] },
      { path: "carriers/wind", kind: "knowledge", reads: 1, writes: 0, calls: [5] },
      { path: "carriers/demand/load", kind: "knowledge", reads: 1, writes: 0, calls: [6] },
      { path: "methods/compare", kind: "knowledge", reads: 1, writes: 0, calls: [7] },
      { path: "data-quality/pypsa-eur/DE", kind: "knowledge", reads: 1, writes: 0, calls: [8] },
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

describe("sessionContext with subagents", () => {
  it("carries each call's id and arguments, for the call route and the unfolded row", () => {
    const ctx = sessionContext([
      message([{ type: "tool-call", id: "c1", name: "read_file", args: { path: "Snakefile" }, summary: "ok" }]),
    ])
    expect(ctx.calls[0].id).toBe("c1")
    expect(ctx.calls[0].args).toEqual({ path: "Snakefile" })
  })

  it("renders a stored value as text: strings as they are, data as indented JSON", () => {
    expect(resultText("rule all:")).toBe("rule all:")
    expect(resultText({ a: [1, 2] })).toBe('{\n  "a": [\n    1,\n    2\n  ]\n}')
    expect(resultText(null)).toBe("null")
  })

  it("nests a subagent's calls under the call that dispatched it, badged with its name", () => {
    const plot: Part = { type: "tool-call", id: "p1", name: "plot", args: { request: "fleet map" }, summary: "ok" }
    const nested = (id: string, name: string, args: Record<string, unknown>): Part => ({
      type: "tool-call",
      id,
      name,
      args,
      summary: "ok",
      agent: "plotter",
      parent_id: "p1",
    })
    const ctx = sessionContext([
      message([
        plot,
        nested("n1", "list_cards", {}),
        nested("n2", "render_card", { plot_id: "network_map", params: {} }),
        call("read_artifact", { name: "report.md" }),
      ]),
    ])
    expect(ctx.calls.map((c) => [c.ordinal, c.name, c.agent, c.parentOrdinal])).toEqual([
      [1, "plot", undefined, undefined],
      [2, "list_cards", "plotter", 1],
      [3, "render_card", "plotter", 1],
      [4, "read_artifact", undefined, undefined],
    ])
    expect(ctx.calls[2].summary).toBe("network_map")
  })

  it("still attributes a subagent's knowledge read to its document", () => {
    const ctx = sessionContext([
      message([
        { type: "tool-call", id: "s1", name: "scope_question", args: { question: "storage?" }, summary: "" },
        {
          type: "tool-call",
          id: "n1",
          name: "get_topic_card",
          args: { topic_id: "storage-dispatch" },
          summary: "",
          agent: "scoper",
          parent_id: "s1",
        },
      ]),
    ])
    expect(ctx.files).toEqual([
      { path: "topics/storage-dispatch", kind: "knowledge", reads: 1, writes: 0, calls: [2] },
    ])
    expect(ctx.calls[1].parentOrdinal).toBe(1)
    expect(ctx.calls[0].dispatches).toBe("scoper")
    expect(ctx.calls[1].dispatches).toBeUndefined()
  })

  it("names each subagent for a reader and knows which tool dispatches it", () => {
    expect(subagentLabel("scoper")).toBe("Scoper")
    expect(subagentLabel("policy_researcher")).toBe("Policy researcher")
    expect(subagentLabel("diagnostician")).toBe("Run diagnostician")
    expect(subagentLabel("results_analyst")).toBe("Results analyst")
    expect(subagentLabel("runner")).toBe("Runner")
    expect(subagentLabel("assumptions_planner")).toBe("Assumptions planner")
    expect(subagentLabel("plotter")).toBe("Plotter")
    expect(subagentLabel("newcomer")).toBe("newcomer")
    expect(dispatchedAgent("scope_question")).toBe("scoper")
    expect(dispatchedAgent("analyse_results")).toBe("results_analyst")
    expect(dispatchedAgent("compile_bundle")).toBe("runner")
    expect(dispatchedAgent("show_assumptions")).toBe("assumptions_planner")
    expect(dispatchedAgent("read_file")).toBeUndefined()
    expect(dispatchedAgent("add_finding")).toBeUndefined()
  })

  it("files the Findings tools with the document writes and summarises a finding by its headline", () => {
    expect(toolTone("add_finding")).toBe("chart-2")
    expect(toolTone("replace_finding")).toBe("chart-2")
    expect(isFindingCall("add_finding")).toBe(true)
    expect(isFindingCall("list_findings")).toBe(false)
    expect(callSummary("add_finding", { figure_id: "a".repeat(32), headline: "Wind dominates" })).toBe(
      "Wind dominates",
    )
  })

  it("leaves a nested call unparented when its parent is not in the session", () => {
    const ctx = sessionContext([
      message([
        {
          type: "tool-call",
          id: "n1",
          name: "list_cards",
          args: {},
          summary: "",
          agent: "plotter",
          parent_id: "gone",
        },
      ]),
    ])
    expect(ctx.calls[0].agent).toBe("plotter")
    expect(ctx.calls[0].parentOrdinal).toBeUndefined()
  })

  it("names subagent documents by subagent and shelf", () => {
    expect(knowledgeTitle("subagents")).toBe("Subagents")
    expect(knowledgeTitle("subagents/plotter/instructions")).toBe("Plotter instructions")
    expect(knowledgeTitle("subagents/plotter/tools")).toBe("Plotter tools")
    expect(knowledgeTitle("subagents/plotter/tools/render_card")).toBe("Plotter · render_card")
  })
})
