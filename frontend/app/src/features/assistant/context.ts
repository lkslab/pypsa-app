/**
 * What a session's agent has touched, derived from the tool calls stored in its
 * messages. Only tools that name a path or a document are attributable:
 * `read_file` and friends on the workdir, the artifact tools on the session's
 * own files, the retrieval tools on the knowledge base and the policy registry.
 * Reads done through a shell or Python command are counted, not listed.
 */
import type { AgentMessageResponse } from "@/lib/api/client"
import { basename } from "@/lib/format"

export interface ContextFile {
  path: string
  /**
   * A workdir path, one of the session's artifacts (report.md, …), or a
   * knowledge document: a card, a policy registry answer, addressed the way
   * the knowledge route reads it.
   */
  kind: "workdir" | "artifact" | "knowledge"
  reads: number
  writes: number
  /** Knowledge documents only: the URL query a policy table was narrowed with. */
  query?: string
}

export interface SessionContext {
  files: ContextFile[]
  /** Shell, Python and snakemake calls, whose reads are not attributable. */
  opaqueCalls: number
}

/** The document path of the instruction text every turn is prompted with. */
export const INSTRUCTIONS_PATH = "instructions"

/** The knowledge tools' default model, matching `DEFAULT_MODEL` on the agent side. */
const DEFAULT_MODEL = "pypsa-eur"

/** How a knowledge tab is named: the document's last segment, or Instructions. */
export function knowledgeTitle(path: string): string {
  if (path === INSTRUCTIONS_PATH) return "Instructions"
  if (path.startsWith("policy/")) return path.slice("policy/".length)
  return basename(path)
}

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

const OPAQUE_TOOLS = new Set(["run_shell", "run_python", "snakemake"])

type Args = Record<string, unknown>

const str = (args: Args, key: string, fallback = ""): string => {
  const raw = args[key]
  const value = typeof raw === "string" ? raw.trim() : ""
  return value || fallback
}

const model = (args: Args) => str(args, "model", DEFAULT_MODEL)
const country = (args: Args) => str(args, "country").toUpperCase()

/** The document a retrieval tool call read, as a path (plus query), or null. */
function knowledgeDocument(name: string, args: Args): { path: string; query?: string } | null {
  switch (name) {
    case "list_topics":
      return { path: `${model(args)}/topics` }
    case "get_topic_card":
      return str(args, "topic_id") ? { path: `${model(args)}/topics/${str(args, "topic_id")}` } : null
    case "get_recipe":
      return str(args, "book") && str(args, "recipe_id")
        ? { path: `${model(args)}/recipes/${str(args, "book")}/${str(args, "recipe_id")}` }
        : null
    case "get_method":
      return str(args, "method_id") ? { path: `${model(args)}/methods/${str(args, "method_id")}` } : null
    case "get_data_quality":
      return country(args) ? { path: `${model(args)}/data-quality/${country(args)}` } : null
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

/** Files and documents in first-touched order, each with how often it was read and written. */
export function sessionContext(messages: AgentMessageResponse[]): SessionContext {
  const files = new Map<string, ContextFile>()
  let opaqueCalls = 0
  const touch = (file: Omit<ContextFile, "reads" | "writes">, access: "read" | "write") => {
    const key = `${file.kind}:${file.path}${file.query ? `?${file.query}` : ""}`
    const entry = files.get(key) ?? { ...file, reads: 0, writes: 0 }
    if (access === "read") entry.reads += 1
    else entry.writes += 1
    files.set(key, entry)
  }
  for (const message of messages) {
    for (const part of message.parts.parts ?? []) {
      if (part.type !== "tool-call") continue
      if (OPAQUE_TOOLS.has(part.name)) {
        opaqueCalls += 1
        continue
      }
      const args = part.args as Args
      const doc = knowledgeDocument(part.name, args)
      if (doc) {
        touch({ kind: "knowledge", ...doc }, "read")
        continue
      }
      const spec = TOOL_ACCESS[part.name]
      if (!spec) continue
      const path = str(args, spec.arg)
      if (!path) continue
      touch({ kind: spec.kind, path }, spec.access)
    }
  }
  return { files: [...files.values()], opaqueCalls }
}
