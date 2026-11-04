/**
 * Binds a report document's code cells to stored outputs by code hash, not position.
 * `cellHash` is SHA-256 hex of the cell code with one trailing newline stripped, as on the backend.
 */
import { createContext, useContext } from "react"
import type { Editor } from "@tiptap/core"
import type { ReportCellEntry, ReportOutputs, ReportRun } from "@/lib/api/client"
import { isCellLanguage } from "./doc/code-block"

export type CellState = "none" | "queued" | "running" | "done" | "stale" | "error"

/** A cell's own bound state plus the output objects it should render, already
 *  resolved against the stored outputs (and, mid-run, the running overlay). */
export interface CellBinding {
  state: CellState
  outputs: Record<string, unknown>[]
}

const NONE_BINDING: CellBinding = { state: "none", outputs: [] }

/** SHA-256 hex of `code`, one trailing newline stripped first (removeSuffix
 *  semantics: only the single trailing `\n`, never a whole trimEnd). */
export async function cellHash(code: string): Promise<string> {
  const stripped = code.endsWith("\n") ? code.slice(0, -1) : code
  const bytes = new TextEncoder().encode(stripped)
  const digest = await crypto.subtle.digest("SHA-256", bytes)
  return Array.from(new Uint8Array(digest))
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("")
}

function outputsState(entry: ReportCellEntry): CellState {
  const { outputs } = entry
  if (outputs.length === 0) return "none"
  if (entry.stale) return "stale"
  return outputs.some((output) => output.output_type === "error") ? "error" : "done"
}

/**
 * One binding per cell. Pass 1 matches by hash, nth-among-equals, so duplicate code binds one entry each.
 * Pass 2 gives unmatched cells the entry unclaimed at their position as `stale`, else `none`.
 * A running run then marks cells at `run.index` `running` and later ones `queued`, keeping their outputs.
 */
export function bindCells(hashes: string[], outputs: ReportOutputs | undefined): CellBinding[] {
  const entries = outputs?.cells ?? []
  const consumed = new Array<boolean>(entries.length).fill(false)

  const queueByHash = new Map<string, number[]>()
  entries.forEach((entry, index) => {
    const queue = queueByHash.get(entry.hash)
    if (queue) queue.push(index)
    else queueByHash.set(entry.hash, [index])
  })
  const cursorByHash = new Map<string, number>()

  const bindings: (CellBinding | null)[] = hashes.map(() => null)

  hashes.forEach((hash, i) => {
    const queue = queueByHash.get(hash)
    if (!queue) return
    const cursor = cursorByHash.get(hash) ?? 0
    if (cursor >= queue.length) return
    cursorByHash.set(hash, cursor + 1)
    const entryIndex = queue[cursor]
    consumed[entryIndex] = true
    bindings[i] = { state: outputsState(entries[entryIndex]), outputs: entries[entryIndex].outputs }
  })

  hashes.forEach((_, i) => {
    if (bindings[i]) return
    if (i < entries.length && !consumed[i]) {
      consumed[i] = true
      bindings[i] = { state: "stale", outputs: entries[i].outputs }
    } else {
      bindings[i] = NONE_BINDING
    }
  })

  let result = bindings as CellBinding[]

  const run = outputs?.run
  if (run && run.state === "running") {
    result = result.map((binding, i) => {
      if (i >= run.total || i < run.index) return binding
      return { ...binding, state: i === run.index ? "running" : "queued" }
    })
  }

  return result
}

/** Every `{python}` code block's own text, in document order. Only a
 *  top-level fence counts, matching the backend's `extract_cells`, so nested fences
 *  cannot shift the stored numbering. */
export function collectCellCodes(editor: Editor): string[] {
  const codes: string[] = []
  editor.state.doc.forEach((node) => {
    if (node.type.name === "codeBlock" && isCellLanguage(node.attrs.language as string | null)) {
      codes.push(node.textContent)
    }
  })
  return codes
}

export interface CellRunState {
  bindings: CellBinding[]
  run: ReportRun | null | undefined
  isRunning: boolean
  /** True from the moment `start` is called (flushing the pending save)
   *  through the run mutation's own request, so a double-click can't post
   *  two runs in the gap before the outputs refetch reports `isRunning`. */
  isStarting: boolean
  /** True while the stop mutation's own request is in flight. */
  isStopping: boolean
  /** Flushes the pending save, then starts a run. `upto` is a 0-based
   *  document cell index (a prefix run); absent runs every cell. Skips the
   *  run entirely when the flush's save did not go through, the save-error
   *  chip is the user feedback for that, not a second toast here. */
  start: (upto?: number) => void
  /** Stops the live run. A no-op server-side when nothing is running. */
  stop: () => void
}

export const CellRunContext = createContext<CellRunState | null>(null)

// A node view can portal outside `CellRunProvider` (a stray mount in a test,
// or a future seam that doesn't wire one up), the same defensive shape
// as any context read. Every cell just reads as
// unbound (`none`) rather than the whole subtree throwing.
const UNBOUND_STATE: CellRunState = {
  bindings: [],
  run: undefined,
  isRunning: false,
  isStarting: false,
  isStopping: false,
  start: () => {},
  stop: () => {},
}

export function useCellRun(): CellRunState {
  return useContext(CellRunContext) ?? UNBOUND_STATE
}
