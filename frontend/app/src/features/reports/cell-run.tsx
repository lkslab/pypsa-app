/**
 * `CellRunProvider`, the one binding context every `CodeCellNodeView` under a
 * report mounts inside (see `ReportEditor.tsx`). The matching rule, the
 * hashing helper and the `useCellRun` hook that reads from it live in
 * `cell-bindings.ts` (import them from there directly), split out the same
 * way `plot-render.ts` splits out of `plot-data.tsx`, since fast-refresh only
 * works when a component file exports nothing else, not even a re-export.
 *
 * `start` awaits the caller's own `flush` (the report's pending debounced
 * save, handed in by `ReportEditor` from `useReportDoc`) before firing the
 * run mutation, so a run always executes the bytes the editor currently
 * holds rather than whatever the server had before the last keystroke. When
 * that flush resolves `false` (the save never landed — a network failure, a
 * server error, or a 409 that adopted someone else's copy instead), `start`
 * skips the run mutation entirely: the existing save-error toast/chip is
 * already the user's feedback for that, and running would otherwise execute
 * stale server bytes while the UI claims the save failed.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import type { Editor, EditorEvents } from "@tiptap/core"
import { useReportOutputs, useRunReport, useStopReportRun } from "@/lib/api/queries"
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
  flush,
  children,
}: {
  reportId: string
  editor: Editor
  /** The report's own `flush` (from `useReportDoc`), awaited by `start`
   *  before it fires the run mutation. Resolves `false` when the save did
   *  not go through, which `start` treats as a reason to skip the run. */
  flush: () => Promise<boolean>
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

  const runMutation = useRunReport()
  const stopMutation = useStopReportRun()

  // True from the click through the awaited flush and the run mutation's own
  // request, so a second click in that window (before the outputs refetch
  // reports `isRunning`) sees the button already disabled instead of posting
  // a second run. A ref, not just the state below, guards `start` itself:
  // two clicks dispatched close enough together can both run before React
  // re-renders the disabled button, so the state flip alone isn't enough to
  // keep the second one from ever calling `flush`/`mutate` at all.
  const starting = useRef(false)
  const [isFlushingForRun, setIsFlushingForRun] = useState(false)

  const start = useCallback(
    (upto?: number) => {
      if (starting.current) return
      starting.current = true
      setIsFlushingForRun(true)
      void flush()
        .then((saved) => {
          if (saved) runMutation.mutate({ reportId, upto })
        })
        .finally(() => {
          starting.current = false
          setIsFlushingForRun(false)
        })
    },
    [flush, runMutation, reportId],
  )
  const stop = useCallback(() => {
    stopMutation.mutate(reportId)
  }, [stopMutation, reportId])

  const isStarting = isFlushingForRun || runMutation.isPending
  const isStopping = stopMutation.isPending

  const value = useMemo<CellRunState>(
    () => ({ bindings, run, isRunning, isStarting, isStopping, start, stop }),
    [bindings, run, isRunning, isStarting, isStopping, start, stop],
  )

  return <CellRunContext.Provider value={value}>{children}</CellRunContext.Provider>
}
