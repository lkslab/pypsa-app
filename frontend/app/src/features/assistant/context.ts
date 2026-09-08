/**
 * What a session's agent has touched, derived from the tool calls stored in its
 * messages. Only tools that name a path are attributable: `read_file` and
 * friends on the workdir, the artifact tools on the session's own files. Reads
 * done through a shell or Python command are counted, not listed.
 */
import type { AgentMessageResponse } from "@/lib/api/client"

export interface ContextFile {
  path: string
  /** A workdir path, or one of the session's artifacts (report.md, …). */
  kind: "workdir" | "artifact"
  reads: number
  writes: number
}

export interface SessionContext {
  files: ContextFile[]
  /** Shell, Python and snakemake calls, whose reads are not attributable. */
  opaqueCalls: number
}

type Access = {
  kind: ContextFile["kind"]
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

/** Files in first-touched order, each with how often it was read and written. */
export function sessionContext(messages: AgentMessageResponse[]): SessionContext {
  const files = new Map<string, ContextFile>()
  let opaqueCalls = 0
  for (const message of messages) {
    for (const part of message.parts.parts ?? []) {
      if (part.type !== "tool-call") continue
      if (OPAQUE_TOOLS.has(part.name)) {
        opaqueCalls += 1
        continue
      }
      const spec = TOOL_ACCESS[part.name]
      if (!spec) continue
      const args = part.args as Record<string, unknown>
      const raw = args[spec.arg]
      const path = typeof raw === "string" ? raw.trim() : ""
      if (!path) continue
      const key = `${spec.kind}:${path}`
      const entry = files.get(key) ?? {
        path,
        kind: spec.kind,
        reads: 0,
        writes: 0,
      }
      if (spec.access === "read") entry.reads += 1
      else entry.writes += 1
      files.set(key, entry)
    }
  }
  return { files: [...files.values()], opaqueCalls }
}
