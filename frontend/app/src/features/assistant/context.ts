/**
 * What a session's agent has touched, derived from the tool calls stored in its
 * messages: every call in order, and the files and documents those calls read
 * or wrote, each pointing back at the calls that touched it. Only tools that
 * name a path or a document are attributable: `read_file` and friends on the
 * workdir, the artifact tools on the session's own files, the retrieval tools
 * on the knowledge base and the policy registry. A shell or Python call is
 * listed with its command, since what it read is not knowable from here. A
 * call a subagent made carries the subagent's name and sits under the call
 * that dispatched it.
 */
import type { AgentMessageResponse } from "@/lib/api/client"
import { basename } from "@/lib/format"

/** A document read beyond the workdir: a card, a registry answer, a tool definition. */
export interface KnowledgeRef {
  path: string
  /** The URL query a policy table was narrowed with, canonical. */
  query?: string
}

export interface ContextFile {
  path: string
  /**
   * A workdir path, one of the session's artifacts (specs.yaml, …), or a
   * knowledge document addressed the way the knowledge route reads it.
   */
  kind: "workdir" | "artifact" | "knowledge"
  reads: number
  writes: number
  /** Knowledge documents only: the URL query a policy table was narrowed with. */
  query?: string
  /** The ordinals of the calls that touched this file, in order. */
  calls: number[]
}

export interface ContextCall {
  /** 1-based position among the session's tool calls. */
  ordinal: number
  /** The model's tool call id, what the call route is addressed by. */
  id: string
  name: string
  /** The arguments the model passed, as stored. */
  args: Record<string, unknown>
  /** The subagent that made this call, when it was not the outer agent. */
  agent?: string
  /** The ordinal of the call that dispatched the subagent making this one. */
  parentOrdinal?: number
  /** The subagent this call dispatched, when it is a dispatch tool. */
  dispatches?: string
  /** The argument that says what the call was about, one line. */
  summary: string
  /** The stored result summary, when the turn recorded one. */
  result: string
  /** The file or document the call touched, when attributable. */
  target?: ContextFile
}

export interface SessionContext {
  files: ContextFile[]
  calls: ContextCall[]
}

/** The document path of the instruction text every turn is prompted with. */
export const INSTRUCTIONS_PATH = "instructions"
/** The document path prefix of the tool definitions the model is handed. */
export const TOOLS_PATH = "tools"
/** The document path prefix of the subagents' instructions and tools. */
export const SUBAGENTS_PATH = "subagents"

/** The knowledge tools' default model, matching `DEFAULT_MODEL` on the agent side. */
const DEFAULT_MODEL = "pypsa-eur"

/** How a reader sees each subagent; the registry keys stay machine names. */
const SUBAGENT_LABEL: Record<string, string> = {
  scoper: "Scoper",
  policy_researcher: "Policy researcher",
  diagnostician: "Run diagnostician",
  results_analyst: "Results analyst",
  runner: "Runner",
  assumptions_planner: "Assumptions planner",
  plotter: "Plotter",
}

/** A subagent's readable name; an unmapped one shows as it is. */
export const subagentLabel = (name: string): string => SUBAGENT_LABEL[name] ?? name

/** The subagent each dispatch tool runs; keep in step with src/agent/subagents.py. */
const DISPATCHES: Record<string, string> = {
  scope_question: "scoper",
  research_policy: "policy_researcher",
  diagnose_run: "diagnostician",
  analyse_results: "results_analyst",
  compile_bundle: "runner",
  show_assumptions: "assumptions_planner",
  plot: "plotter",
}

/** The subagent a tool dispatches, or undefined for a tool that does its own work. */
export const dispatchedAgent = (tool: string): string | undefined => DISPATCHES[tool]

/** How a knowledge tab is named: the document's last segment, or Instructions. */
export function knowledgeTitle(path: string): string {
  if (path === INSTRUCTIONS_PATH) return "Instructions"
  if (path === TOOLS_PATH) return "Tools"
  if (path === SUBAGENTS_PATH) return "Subagents"
  if (path.startsWith("policy/")) return path.slice("policy/".length)
  if (path.startsWith(`${SUBAGENTS_PATH}/`)) {
    // subagents/<name>/instructions -> "<Label> instructions",
    // subagents/<name>/tools/<tool> -> "<Label> · <tool>"
    const [name, shelf, tool] = path.split("/").slice(1)
    const label = subagentLabel(name)
    if (shelf === INSTRUCTIONS_PATH) return `${label} instructions`
    return tool ? `${label} · ${tool}` : `${label} tools`
  }
  return basename(path)
}

/**
 * The chart tone a tool is coloured with, by family, so a call and the file it
 * touched share a colour: knowledge retrieval, files and artifacts, commands,
 * the policy registry, and everything else (plots, bundles, checks, reports).
 * Never colour alone: every chip also carries the tool's name.
 */
export type Tone = "chart-1" | "chart-2" | "chart-3" | "chart-4" | "chart-5"

const TONES: Record<string, Tone> = {
  list_topics: "chart-1",
  get_topic_card: "chart-1",
  list_carriers: "chart-1",
  get_carrier: "chart-1",
  // Pre-rename sessions: the knowledge route still serves this shelf.
  get_recipe: "chart-1",
  get_method: "chart-1",
  get_data_quality: "chart-1",
  list_toy_models: "chart-1",
  open_toy_model: "chart-1",
  read_toy_code: "chart-1",
  show_toy_figure: "chart-1",
  read_file: "chart-2",
  write_file: "chart-2",
  edit_file: "chart-2",
  read_artifact: "chart-2",
  write_artifact: "chart-2",
  edit_artifact: "chart-2",
  attach_figure: "chart-2",
  promote_network: "chart-2",
  run_shell: "chart-3",
  run_python: "chart-3",
  snakemake: "chart-3",
  create_workspace: "chart-3",
  get_run_status: "chart-3",
  get_runs: "chart-3",
  get_scenarios: "chart-3",
  get_policy_coverage: "chart-5",
  query_policy: "chart-5",
  // The plotter's own tools, next to the plot call that dispatches it.
  list_cards: "chart-4",
  render_card: "chart-4",
  // The two research dispatches share their subagent's family colour.
  scope_question: "chart-1",
  research_policy: "chart-5",
  // The post-oracle dispatches: the diagnostician runs commands, the analyst plots.
  diagnose_run: "chart-3",
  analyse_results: "chart-4",
  // The Findings tools, document writes like the artifact calls they sit next to.
  add_finding: "chart-2",
  replace_finding: "chart-2",
  remove_finding: "chart-2",
  list_findings: "chart-2",
  // The Runner and its own tools: bundle.yaml writes, and the fold preview.
  compile_bundle: "chart-2",
  write_bundle: "chart-2",
  edit_bundle: "chart-2",
  preview_submission: "chart-4",
}

export const toolTone = (name: string): Tone => TONES[name] ?? "chart-4"

/** The tools that change Findings, the session's plots-only report. */
const FINDING_TOOLS = new Set(["add_finding", "replace_finding", "remove_finding"])

/** Whether a call changed the session's Findings. */
export const isFindingCall = (name: string): boolean => FINDING_TOOLS.has(name)

type Access = {
  kind: "workdir" | "artifact"
  arg: "path" | "name"
  access: "read" | "write"
}

const TOOL_ACCESS: Record<string, Access> = {
  read_file: { kind: "workdir", arg: "path", access: "read" },
  attach_figure: { kind: "workdir", arg: "path", access: "read" },
  promote_network: { kind: "workdir", arg: "path", access: "read" },
  write_file: { kind: "workdir", arg: "path", access: "write" },
  edit_file: { kind: "workdir", arg: "path", access: "write" },
  read_artifact: { kind: "artifact", arg: "name", access: "read" },
  write_artifact: { kind: "artifact", arg: "name", access: "write" },
  edit_artifact: { kind: "artifact", arg: "name", access: "write" },
}

/** The arguments that say what a call was about, most telling first. */
const SUMMARY_ARGS = [
  "headline",
  "command",
  "script",
  "path",
  "name",
  "topic_id",
  "carrier_id",
  "recipe_id",
  "method_id",
  "country",
  "targets",
  "run_id",
  "variant",
  "card",
  "title",
]

type Args = Record<string, unknown>

const str = (args: Args, key: string, fallback = ""): string => {
  const raw = args[key]
  const value = typeof raw === "string" ? raw.trim() : ""
  return value || fallback
}

const model = (args: Args) => str(args, "model", DEFAULT_MODEL)
const country = (args: Args) => str(args, "country").toUpperCase()

/** The document a retrieval tool call read, or null. */
function knowledgeDocument(name: string, args: Args): KnowledgeRef | null {
  switch (name) {
    case "list_topics":
      return { path: "topics" }
    case "get_topic_card":
      return str(args, "topic_id") ? { path: `topics/${str(args, "topic_id")}` } : null
    case "list_carriers":
      return { path: "carriers" }
    case "get_carrier": {
      const id = str(args, "carrier_id")
      if (!id) return null
      const book = str(args, "book")
      return { path: book ? `carriers/${book}/${id}` : `carriers/${id}` }
    }
    // Pre-rename sessions: the knowledge route still serves this shelf.
    case "get_recipe":
      return str(args, "book") && str(args, "recipe_id")
        ? { path: `recipes/${str(args, "book")}/${str(args, "recipe_id")}` }
        : null
    case "get_method":
      return str(args, "method_id") ? { path: `methods/${str(args, "method_id")}` } : null
    case "list_toy_models":
      return { path: "toymodels" }
    case "open_toy_model":
    case "show_toy_figure":
      return str(args, "slug") ? { path: `toymodels/${str(args, "slug")}` } : null
    case "read_toy_code":
      return str(args, "slug") ? { path: `toymodels/${str(args, "slug")}/model.py` } : null
    case "get_data_quality":
      return country(args) ? { path: `data-quality/${model(args)}/${country(args)}` } : null
    case "get_policy_coverage":
      return country(args) ? { path: `policy/${country(args)}/coverage` } : null
    case "query_policy": {
      if (!country(args) || !str(args, "table")) return null
      const filters = new URLSearchParams()
      for (const key of ["year", "technology", "scenario"]) {
        const raw = args[key]
        if (typeof raw === "number" || (typeof raw === "string" && raw.trim())) filters.set(key, String(raw).trim())
      }
      const query = filters.toString()
      return { path: `policy/${country(args)}/${str(args, "table")}`, ...(query ? { query } : {}) }
    }
    default:
      return null
  }
}

/** A call's stored arguments or return as text: a string as it is, anything else as indented JSON. */
export function resultText(value: unknown): string {
  if (typeof value === "string") return value
  return JSON.stringify(value, null, 2) ?? ""
}

const SUMMARY_MAX = 120

/** One line saying what a call was about: its command, its path, its topic. */
export function callSummary(name: string, args: Args): string {
  const doc = knowledgeDocument(name, args)
  if (doc) return doc.query ? `${doc.path}?${decodeURIComponent(doc.query)}` : doc.path
  const key = SUMMARY_ARGS.find((k) => str(args, k))
  const raw = key ? str(args, key) : Object.values(args).find((v): v is string => typeof v === "string" && !!v.trim())
  const line = (raw ?? "").split("\n")[0].trim()
  return line.length > SUMMARY_MAX ? `${line.slice(0, SUMMARY_MAX - 1)}…` : line
}

/** Files in first-touched order with the calls that touched them, and every call in order. */
export function sessionContext(messages: AgentMessageResponse[]): SessionContext {
  const files = new Map<string, ContextFile>()
  const calls: ContextCall[] = []
  // Tool call id -> ordinal, so a subagent's call finds the call that dispatched it.
  const ordinals = new Map<string, number>()
  const touch = (
    file: Omit<ContextFile, "reads" | "writes" | "calls">,
    access: "read" | "write",
    ordinal: number,
  ): ContextFile => {
    const key = `${file.kind}:${file.path}${file.query ? `?${file.query}` : ""}`
    const entry = files.get(key) ?? { ...file, reads: 0, writes: 0, calls: [] }
    if (access === "read") entry.reads += 1
    else entry.writes += 1
    entry.calls.push(ordinal)
    files.set(key, entry)
    return entry
  }
  for (const message of messages) {
    for (const part of message.parts.parts ?? []) {
      if (part.type !== "tool-call") continue
      const args = (part.args ?? {}) as Args
      const ordinal = calls.length + 1
      ordinals.set(part.id, ordinal)
      const call: ContextCall = {
        ordinal,
        id: part.id,
        name: part.name,
        args,
        summary: callSummary(part.name, args),
        result: part.summary ?? "",
      }
      if (part.agent) {
        call.agent = part.agent
        const parent = part.parent_id ? ordinals.get(part.parent_id) : undefined
        if (parent) call.parentOrdinal = parent
      }
      const dispatched = dispatchedAgent(part.name)
      if (dispatched) call.dispatches = dispatched
      const doc = knowledgeDocument(part.name, args)
      if (doc) {
        call.target = touch({ kind: "knowledge", ...doc }, "read", ordinal)
      } else {
        const spec = TOOL_ACCESS[part.name]
        const path = spec ? str(args, spec.arg) : ""
        if (spec && path) call.target = touch({ kind: spec.kind, path }, spec.access, ordinal)
      }
      calls.push(call)
    }
  }
  return { files: [...files.values()], calls }
}
