/**
 * The report being edited, and the policy for keeping it.
 *
 * The body's working truth is the Tiptap editor itself, not React state — the
 * document mutates through ProseMirror transactions on every keystroke, and
 * mirroring that into a rerun-on-every-edit React state would fight the
 * editor rather than host it. A save reads the editor fresh
 * (`editorMarkdown`) at send time, the same way the CodeMirror editor this
 * replaces read its own text at parse time. Metadata — name, timestamps,
 * project and role — is small and does live in React state, since renaming
 * and the saved/saving beat need to rerender.
 *
 * Saves are serialized and read the editor at send time, so a burst of edits
 * cannot 409 against the app's own previous save. A save refused because
 * someone else saved first adopts the server's copy into both the metadata
 * and the editor's own content, so what's on screen is never behind what the
 * server actually holds, and says so with a toast — but the edit that lost
 * the race is not simply thrown away: it stashes the same way a failed save
 * does, so reopening the tab (or a deliberate retry) can still bring it back.
 * Any other failure leaves the edit in place, in memory, and stashes it too.
 * There is no browser-local copy beyond that stash: a stale layout
 * resurfacing in one browser and nowhere else was worse than not saving.
 */
import { useCallback, useEffect, useRef, useState } from "react"
import { useNavigate } from "react-router"
import { toast } from "sonner"
import type { Editor } from "@tiptap/core"
import { errorMessage, type ReportResponse } from "@/lib/api/client"
import { ReportConflictError, useReport, useSaveReport } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { projectPath } from "@/lib/open"
import { clearDirty, markDirty } from "@/stores/dirty"
import { clearStash, peekStash, stashDraft } from "@/stores/report-drafts"
import { tabKey } from "@/stores/tabs"
import { editorMarkdown, newReportEditor } from "./doc/editor"

const SAVE_DEBOUNCE_MS = 800
const PLACEHOLDER = "Write, press / for blocks, or ask the assistant"

export type SaveState = "saved" | "saving" | "error"

export interface ReportDoc {
  report: ReportResponse | null
  editor: Editor | null
  saveState: SaveState
  /** Why the last save failed, for the chip to show. null when nothing failed. */
  saveError: string | null
  /** Send the failed save again, without waiting for the next edit. */
  retry: () => void
  /** Rewrite the title. Schedules the save on the same beat as a body edit. */
  rename: (name: string) => void
  isLoading: boolean
  error: unknown
  refetch: () => void
}

export function useReportDoc(reportId: string | undefined): ReportDoc {
  const { data: fetched, isLoading, error, refetch } = useReport(reportId)
  const save = useSaveReport()
  const navigate = useNavigate()

  const [meta, setMeta] = useState<ReportResponse | null>(null)
  const [editor, setEditor] = useState<Editor | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)
  // Saving comes from the mutation itself, not a local flag, so it tracks the
  // request in flight rather than the debounce waiting to send it.
  const saveState: SaveState = save.isPending ? "saving" : saveError ? "error" : "saved"

  // The metadata as the pending save will read it, since setState is not immediate.
  const current = useRef<ReportResponse | null>(null)
  const editorRef = useRef<Editor | null>(null)
  const apply = useCallback((next: ReportResponse) => {
    current.current = next
    setMeta(next)
  }, [])

  const saveRef = useRef(save)
  saveRef.current = save

  // The markdown a save sends is a plain string snapshot, taken synchronously
  // when `flush` fires — never re-read from `editorRef` inside this async
  // function. Closing the tab destroys the editor in a sibling effect's
  // cleanup in the same synchronous pass that calls `flush`, so a snapshot
  // taken here, after that destroy has already happened, would read nothing.
  const send = useCallback(
    async (meta: ReportResponse, markdown: string) => {
      try {
        const saved = await saveRef.current.mutateAsync({
          id: meta.id,
          body: { updated_at: meta.updated_at, name: meta.name, markdown },
        })
        // Keep the local metadata — a rename may have landed since — take the new token.
        const latest = current.current
        if (latest && latest.id === saved.id) apply({ ...latest, updated_at: saved.updated_at, markdown })
        setSaveError(null)
        clearStash(meta.id)
        clearDirty(tabKey({ kind: "report", reportId: meta.id }))
      } catch (thrown) {
        if (thrown instanceof ReportConflictError && thrown.current) {
          const server = thrown.current
          const latest = current.current
          // The edit that lost the race is not thrown away — it stashes exactly
          // like a failed save, so reopening the tab can still recover it. What
          // is on screen adopts the server's copy right away, so it never lags
          // behind what the server actually holds.
          if (latest) {
            stashDraft(meta.id, {
              report: { ...latest, markdown },
              error: "This report changed elsewhere. Your edit was not saved.",
            })
          }
          apply(server)
          const liveEditor = editorRef.current
          if (liveEditor && !liveEditor.isDestroyed) {
            liveEditor.commands.setContent(server.markdown, { contentType: "markdown", emitUpdate: false })
          }
          setSaveError(null)
          markDirty(tabKey({ kind: "report", reportId: server.id }))
          toast.warning("This report was changed elsewhere — reloaded the newer version.")
          return
        }
        // This branch runs even after the tab unmounted, which is what makes the
        // stash sufficient: every path that can lose edits comes through here.
        const message = errorMessage(thrown)
        setSaveError(message)
        const latest = current.current
        if (latest) stashDraft(meta.id, { report: { ...latest, markdown }, error: message })
        markDirty(tabKey({ kind: "report", reportId: meta.id }))
        // The report's place in its project workspace, so the recovery works from
        // anywhere in the app. A report filed nowhere has no address to offer.
        const target = meta.project_id
          ? projectPath(meta.project_id, { kind: "report", reportId: meta.id })
          : undefined
        // One id, so a burst of failing debounced saves updates a single toast. The
        // action is what makes a failure the user has already navigated away from
        // recoverable at all.
        toast.error(`Could not save report — ${message}`, {
          id: `report-save-${meta.id}`,
          action: target ? { label: "Open report", onClick: () => navigate(target) } : undefined,
        })
      }
    },
    [apply, navigate],
  )

  // One save at a time, so the next one always sees the token the last one got.
  const chain = useRef<Promise<void>>(Promise.resolve())
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pending = useRef(false)

  const flush = useCallback(() => {
    if (!pending.current) return chain.current
    pending.current = false
    if (timer.current) clearTimeout(timer.current)
    const meta = current.current
    const liveEditor = editorRef.current
    if (!meta?.id || !liveEditor) return chain.current
    const markdown = editorMarkdown(liveEditor)
    chain.current = chain.current.then(
      () => send(meta, markdown),
      () => send(meta, markdown),
    )
    return chain.current
  }, [send])

  const schedule = useCallback(() => {
    if (!current.current?.id) return
    pending.current = true
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => void flush(), SAVE_DEBOUNCE_MS)
  }, [flush])

  const patchMeta = useCallback(
    (fn: (report: ReportResponse) => ReportResponse) => {
      const prev = current.current
      if (!prev) return
      apply(fn(prev))
      schedule()
    },
    [apply, schedule],
  )

  const rename = useCallback((name: string) => patchMeta((report) => ({ ...report, name })), [patchMeta])

  // Seed on arrival, by identity rather than by value: the server's own copy
  // of the report already being edited must not clobber the draft mid-edit.
  // Creation is deliberately its own effect, with no cleanup tied to
  // `[fetched]`: a save's `qc.setQueryData` hands `useReport` a new object
  // for the same report, and an effect's cleanup runs on every dependency
  // change, not only on unmount — a cleanup here would destroy a perfectly
  // live editor out from under the page on every successful save. Destruction
  // lives in the next effect instead, which depends on nothing and so only
  // ever runs once, on the real unmount.
  const seeded = useRef<string | null>(null)
  useEffect(() => {
    if (!fetched || seeded.current === fetched.id) return
    seeded.current = fetched.id

    // Edits whose save failed outrank the server's copy, which does not have them.
    // If someone else saved meanwhile, the next save 409s and conflict adoption wins.
    const stashed = peekStash(fetched.id)
    const source = stashed?.report ?? fetched
    apply(source)
    if (stashed) setSaveError(stashed.error)

    const created = newReportEditor({
      content: source.markdown,
      editable: canEdit(source.effective_role),
      placeholder: PLACEHOLDER,
      onUpdate: () => schedule(),
    })
    editorRef.current = created
    setEditor(created)
    // ProseMirror measures the DOM, which jsdom does not do, so tests drive
    // edits through the editor's own transaction API instead of simulated
    // typing — the same seam the CodeMirror editor this replaces exposed.
    if (import.meta.env.MODE === "test") {
      ;(globalThis as Record<string, unknown>).__reportEditor = created
    }
    // Runs once per report arrival (guarded by `seeded` above), not per render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetched])

  // The role can only be read once the report has loaded; keep the live
  // editor in step if a stale role were ever replaced by a fresher fetch.
  useEffect(() => {
    if (meta) editorRef.current?.setEditable(canEdit(meta.effective_role))
  }, [meta])

  // Closing the tab right after an edit must not drop the debounced save.
  // Declared (and so cleaned up) before the destroy effect below: React runs
  // cleanups in declaration order, and this one has to read the editor while
  // it is still alive.
  useEffect(
    () => () => {
      void flush()
    },
    [flush],
  )

  useEffect(
    () => () => {
      editorRef.current?.destroy()
      editorRef.current = null
      if (import.meta.env.MODE === "test") {
        delete (globalThis as Record<string, unknown>).__reportEditor
      }
    },
    [],
  )

  // A reload or a close cannot wait for the debounce, and a failed save leaves
  // work that exists nowhere else. Warn rather than lose it silently.
  useEffect(() => {
    if (saveState !== "error" && !pending.current) return
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      void flush()
      e.preventDefault()
    }
    window.addEventListener("beforeunload", onBeforeUnload)
    return () => window.removeEventListener("beforeunload", onBeforeUnload)
  }, [saveState, flush])

  const retry = useCallback(() => {
    pending.current = true
    void flush()
  }, [flush])

  return { report: meta, editor, saveState, saveError, retry, rename, isLoading, error, refetch }
}
