/**
 * `CellRunProvider`, the one binding context every `CodeCellNodeView` under a
 * report mounts inside (see `ReportEditor.tsx`). The matching rule, the
 * hashing helper and the `useCellRun` hook that reads from it live in
 * `cell-bindings.ts` (import them from there directly), split out the same
 * way `plot-render.ts` splits out of `plot-data.tsx`, since fast-refresh only
 * works when a component file exports nothing else, not even a re-export.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import type { Editor, EditorEvents } from "@tiptap/core"
import { useReportOutputs } from "@/lib/api/queries"
import { bindCells, CellRunContext, cellHash, collectCellCodes, type CellRunState } from "./cell-bindings"

// Re-hashing on every keystroke would hash the whole doc's cells that often;
// a burst of edits settles onto one recompute instead.
const HASH_DEBOUNCE_MS = 300

/**
 * Mounted once per open report (inside `ReportEditor`, alongside its other
 * providers), so every `CodeCellNodeView` under it shares one hashing pass
 * and one outputs query rather than each cell polling on its own.
 */
export function CellRunProvider({
  reportId,
  editor,
  children,
}: {
  reportId: string
  editor: Editor
  children: ReactNode
}) {
  const [hashes, setHashes] = useState<string[]>([])

  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | null = null
    // Guards a recompute in flight against a later one finishing first (out
    // of order microtask scheduling on rapid edits): only the most recently
    // started recompute is allowed to commit its result.
    let generation = 0

    const recompute = () => {
      const mine = ++generation
      const codes = collectCellCodes(editor)
      void Promise.all(codes.map(cellHash)).then((computed) => {
        if (cancelled || mine !== generation) return
        setHashes(computed)
      })
    }

    recompute()

    const onTransaction = ({ transaction }: EditorEvents["transaction"]) => {
      if (!transaction.docChanged) return
      if (timer) clearTimeout(timer)
      timer = setTimeout(recompute, HASH_DEBOUNCE_MS)
    }
    editor.on("transaction", onTransaction)
    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
      editor.off("transaction", onTransaction)
    }
  }, [editor])

  const { data } = useReportOutputs(reportId)
  const bindings = useMemo(() => bindCells(hashes, data), [hashes, data])
  const run = data?.run
  const isRunning = run?.state === "running"

  // Stable no-ops rather than fresh closures every render, so a consumer
  // memoizing on `useCellRun()`'s return doesn't see a new function each time.
  const start = useRef(() => {}).current
  const stop = useRef(() => {}).current

  const value = useMemo<CellRunState>(
    () => ({ bindings, run, isRunning, start, stop }),
    [bindings, run, isRunning, start, stop],
  )

  return <CellRunContext.Provider value={value}>{children}</CellRunContext.Provider>
}
