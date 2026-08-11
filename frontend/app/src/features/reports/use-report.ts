/**
 * The report being edited, and the policy for keeping it.
 *
 * Edits land in a local draft immediately and reach the server on a debounce,
 * because dragging a block rewrites the whole document. Each save carries the
 * `updated_at` it was based on: if someone else saved in between, the server
 * refuses and hands back what it has, which the draft adopts — the other writer's
 * version wins and the reader is told, rather than one silently overwriting the
 * other.
 *
 * Saves are serialized and read the draft at send time, so a burst of edits
 * cannot 409 against the app's own previous save.
 *
 * A report that cannot be saved at all (the read-only demo) still edits, in
 * memory, and says so. There is no browser-local copy: a stale layout resurfacing
 * in one browser and nowhere else was worse than not saving.
 */
import { useCallback, useEffect, useRef, useState } from "react"
import { toast } from "sonner"
import { ReportConflictError, useSaveReport } from "@/lib/api/queries"
import type { ReportContent, ReportResponse } from "./blocks"

const SAVE_DEBOUNCE_MS = 800

export interface ReportDraft {
  report: ReportResponse | null
  /** Rewrite the document. Schedules the save. */
  update: (fn: (content: ReportContent) => ReportContent) => void
  rename: (name: string) => void
  /** Attach or detach networks, in the order given. Schedules the save. */
  setNetworks: (ids: string[]) => void
  /** The server is not holding these edits (demo deployment, or a failed save). */
  unsaved: boolean
  saving: boolean
}

/**
 * ``source`` is the report as the server last described it, or one with an empty
 * id for the unsavable case. Switching reports reseeds the draft.
 */
export function useReportDraft(source: ReportResponse | null): ReportDraft {
  const save = useSaveReport()
  const [draft, setDraft] = useState<ReportResponse | null>(source)
  const [unsaved, setUnsaved] = useState(false)

  // The draft as the pending save will read it, since setState is not immediate.
  const current = useRef<ReportResponse | null>(source)
  const apply = useCallback((next: ReportResponse | null) => {
    current.current = next
    setDraft(next)
  }, [])

  const saveRef = useRef(save)
  saveRef.current = save

  const send = useCallback(async () => {
    const report = current.current
    if (!report?.id) return
    try {
      const saved = await saveRef.current.mutateAsync({
        id: report.id,
        body: {
          updated_at: report.updated_at,
          name: report.name,
          content: report.content,
          network_ids: report.network_ids,
        },
      })
      // Keep the local document — edits may have landed since — take the new token.
      const latest = current.current
      if (latest && latest.id === saved.id) apply({ ...latest, updated_at: saved.updated_at })
      setUnsaved(false)
    } catch (error) {
      if (error instanceof ReportConflictError && error.current) {
        apply(error.current)
        seeded.current = error.current.id
        setUnsaved(false)
        toast.warning("This report was changed elsewhere — reloaded the newer version.")
        return
      }
      setUnsaved(true)
    }
  }, [apply])

  // One save at a time, so the next one always sees the token the last one got.
  const chain = useRef<Promise<void>>(Promise.resolve())
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pending = useRef(false)

  const flush = useCallback(() => {
    if (!pending.current) return chain.current
    pending.current = false
    if (timer.current) clearTimeout(timer.current)
    chain.current = chain.current.then(send, send)
    return chain.current
  }, [send])

  const schedule = useCallback(
    (next: ReportResponse) => {
      if (!next.id) {
        setUnsaved(true)
        return
      }
      pending.current = true
      if (timer.current) clearTimeout(timer.current)
      timer.current = setTimeout(() => void flush(), SAVE_DEBOUNCE_MS)
    },
    [flush],
  )

  // Seed on arrival and on every switch, by identity rather than by value: the
  // server's copy of the report already being edited must not clobber the draft.
  const seeded = useRef<string | null>(null)
  useEffect(() => {
    if (!source || seeded.current === source.id) return
    seeded.current = source.id
    apply(source)
    setUnsaved(!source.id)
  }, [source, apply])

  // Closing the tab right after an edit must not drop the debounced save.
  useEffect(
    () => () => {
      void flush()
    },
    [flush],
  )

  // A reload or a close cannot wait for the debounce, and a failed save leaves
  // work that exists nowhere else. Warn rather than lose it silently.
  useEffect(() => {
    if (!unsaved && !pending.current) return
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      void flush()
      e.preventDefault()
    }
    window.addEventListener("beforeunload", onBeforeUnload)
    return () => window.removeEventListener("beforeunload", onBeforeUnload)
  }, [unsaved, flush])

  const patch = useCallback(
    (fn: (report: ReportResponse) => ReportResponse) => {
      const prev = current.current
      if (!prev) return
      const next = fn(prev)
      apply(next)
      schedule(next)
    },
    [apply, schedule],
  )

  const update = useCallback(
    (fn: (content: ReportContent) => ReportContent) =>
      patch((report) => ({ ...report, content: fn(report.content) })),
    [patch],
  )

  const rename = useCallback((name: string) => patch((report) => ({ ...report, name })), [patch])

  const setNetworks = useCallback(
    (ids: string[]) => patch((report) => ({ ...report, network_ids: ids })),
    [patch],
  )

  return { report: draft, update, rename, setNetworks, unsaved, saving: save.isPending }
}
