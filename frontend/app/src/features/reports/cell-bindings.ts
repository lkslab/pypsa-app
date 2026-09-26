/**
 * Binds a report document's code cells to the run sidecar's last-known
 * outputs, by code hash rather than document position, so a cell that moved
 * (drag-reordered) or a document that gained/lost cells elsewhere still shows
 * the right output under the right cell. `bindCells` is the pure matching
 * rule (unit-tested on its own in `cell-run.test.ts`); `useCellRun` and the
 * context it reads sit here too, split out of `cell-run.tsx` (which stays
 * JSX-only, `CellRunProvider`) the same way `plot-render.ts` splits out of
 * `plot-data.tsx`, since fast-refresh only works when a component file
 * exports nothing else.
 *
 * Cell code hash, both sides: SHA-256 hex of the cell's UTF-8 code text with
 * one trailing newline stripped (`cellHash` below; the backend computes the
 * same hash the same way, see the sidecar's `ReportCellEntry.hash`).
 */
import { createContext, useContext } from "react"
import type { Editor } from "@tiptap/core"
import type { ReportOutputs, ReportRun } from "@/lib/api/client"
import { isCellLanguage } from "./doc/code-block"

export type CellState = "none" | "queued" | "running" | "done" | "stale" | "error"

/** A cell's own bound state plus the output objects it should render, already
 *  resolved against the run sidecar (and, mid-run, the running overlay). */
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

function outputsState(outputs: Record<string, unknown>[]): CellState {
  if (outputs.length === 0) return "none"
  return outputs.some((output) => output.output_type === "error") ? "error" : "done"
}

/**
 * Pure and unit-testable: given the document's current cell hashes (in
 * document order) and the sidecar's outputs, produce one binding per cell.
 *
 * Pass 1 matches by hash, nth-among-equals: among sidecar entries sharing a
 * hash, the first cell carrying that hash claims the first such entry, the
 * second claims the second, and so on, so duplicate cell code still binds
 * one entry each rather than every duplicate racing for the same one. An
 * empty-outputs match is `none`; an `error` output makes it `error`;
 * otherwise `done`.
 *
 * Pass 2 gives every cell pass 1 left unmatched a fallback: the sidecar entry
 * still unclaimed at that cell's own document position, shown `stale` (the
 * hash changed, but the old output is still worth showing dimmed), or `none`
 * when no such entry exists either.
 *
 * A `running` run then overlays cells `i < run.total`: `i < run.index` keep
 * whatever pass 1/2 already bound, `i === run.index` becomes `running`, and
 * `i > run.index` becomes `queued`. In both cases the bound outputs (if
 * any, from a previous run) stay in the binding, only the state changes.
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
    bindings[i] = { state: outputsState(entries[entryIndex].outputs), outputs: entries[entryIndex].outputs }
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
 *  top-level fence (a direct child of `doc`) counts, matching the backend's
 *  `extract_cells`, which only accepts a `{python}` fence opener flush at
 *  column 0: a top-level code block is exactly what this editor serializes
 *  at column 0, while one nested in a blockquote or list serializes
 *  prefixed or indented, so either is not a cell to the backend and must
 *  not be one here, or every later binding would shift against the
 *  sidecar's own numbering. `CodeCellNodeView`'s ordinal walk and the
 *  node-view factory in `doc/code-block.ts` apply the same top-level rule,
 *  so editor, provider and backend agree on what counts as a cell. */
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
// `useReportProjectId` gives `FigureNodeView`. Every cell just reads as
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
