/**
 * The report being edited, and the policy for keeping it.
 *
 * The body's working truth is the Tiptap editor itself, not React state. The
 * document mutates through ProseMirror transactions on every keystroke, and
 * mirroring that into a rerun-on-every-edit React state would fight the
 * editor rather than host it. A save reads the editor fresh
 * (`editorMarkdown`) at flush time, the moment the debounce fires or the
 * tab closes, the same way the CodeMirror editor this replaces read its own
 * text at parse time. Metadata (name, timestamps, project and role) is
 * small and does live in React state, since renaming and the saved/saving
 * beat need to rerender.
 *
 * Saves are serialized and read the editor at flush time, so a burst of edits
 * cannot 409 against the app's own previous save. A save refused because
 * someone else saved first adopts the server's copy into both the metadata
 * and the editor's own content, so what's on screen is never behind what the
 * server actually holds, and says so with a toast. The edit that lost
 * the race is not simply thrown away, it stashes the same way a failed save
 * does, so reopening the tab (or a deliberate retry) can still bring it back.
 * Any other failure leaves the edit in place, in memory, and stashes it too.
 * There is no browser-local copy beyond that stash, a stale layout
 * resurfacing in one browser and nowhere else was worse than not saving.
 */
import { useCallback, useEffect, useRef, useState } from "react"
import { useNavigate } from "react-router"
import type { Editor } from "@tiptap/core"
import type { ReportResponse } from "@/lib/api/types"
import { ReportConflictError, useReport, useSaveReport, toast } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { clearDirty, markDirty } from "@/workspace"
import { tabHref, tabKey } from "@/workspace"
import { copyToClipboard } from "@/lib/clipboard"
import { useAtItems } from "./at-items"
import { clearStash, peekStash, stashDraft } from "./drafts"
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
  /** Fires any pending debounce and awaits the save chain, so a caller (a
   *  run) that reads the editor's saved bytes right after this resolves never
   *  races the debounce that would otherwise still be waiting to send them.
   *  Resolves to whether the save actually landed: a network failure, a
   *  server error, or a 409 that adopted someone else's copy instead all
   *  resolve `false` (the existing save-error toast/chip is the user
   *  feedback for that; a caller must not act as though its own edit made
   *  it to the server), a report with nothing pending resolves `true`. */
  flush: () => Promise<boolean>
  /** Edits from an earlier session that were never saved, offered rather than applied. */
  draft: { markdown: string; restore: () => void; discard: () => void } | null
}

export function useReportDoc(reportId: string | undefined): ReportDoc {
  const { data: fetched } = useReport(reportId)
  const atItems = useAtItems(fetched && canEdit(fetched.effective_role) ? fetched.project_id : "")
  // The suggestion plugin reads the current function through this ref (via `getItems`), so no request
  // is issued per keystroke and a list landing later is seen by the next one.
  const atItemsRef = useRef(atItems)
  useEffect(() => {
    atItemsRef.current = atItems
  })
  const save = useSaveReport()
  const navigate = useNavigate()

  const [meta, setMeta] = useState<ReportResponse | null>(null)
  const [editor, setEditor] = useState<Editor | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [stashedMarkdown, setStashedMarkdown] = useState<string | null>(null)
  // Read by `send`: a save landing while the banner is up must not clear the stash it offers.
  const draftOpen = useRef(false)
  // Saving comes from the mutation itself, not a local flag, so it tracks the
  // request in flight rather than the debounce waiting to send it.
  const saveState: SaveState = save.isPending ? "saving" : saveError ? "error" : "saved"

  // The metadata as the pending save will read it, since setState is not immediate.
  const current = useRef<ReportResponse | null>(null)
  const editorRef = useRef<Editor | null>(null)
  // Bumped every time a conflict adopts the server's copy. A save queued in
  // `chain` behind the one that conflicted captured its markdown before that
  // adoption, but by the time its turn comes up `current.current.updated_at`
  // already matches the newly adopted token, so, read fresh, it would look
  // like a legitimate save and succeed, silently overwriting the co-author's
  // version with stale content. `flush` captures the generation a save is
  // queued under, `send` compares it against the live one and drops the send
  // if a conflict landed in between.
  const conflictGen = useRef(0)
  const apply = useCallback((next: ReportResponse) => {
    current.current = next
    setMeta(next)
  }, [])

  const saveRef = useRef(save)
  saveRef.current = save

  // Hoisted above `send`, which disarms both on a conflict: a keystroke typed
  // while the losing save was in flight re-arms this debounce, and left alone
  // it would still fire after adoption, replaying the (already-overwritten)
  // editor content as a spurious save whose success path clears the very
  // stash the conflict just wrote.
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pending = useRef(false)

  // The markdown a save sends is a plain string snapshot, taken synchronously
  // when `flush` fires, never re-read from `editorRef` inside this async
  // function. Closing the tab destroys the editor in a sibling effect's
  // cleanup in the same synchronous pass that calls `flush`, so a snapshot
  // taken here, after that destroy has already happened, would read nothing.
  const send = useCallback(
    async (meta: ReportResponse, markdown: string, generation: number): Promise<boolean> => {
      if (generation !== conflictGen.current) {
        // A conflict adopted the server's copy after this save was queued but
        // before its turn came up. Drop it rather than send it, the stash and
        // the adopted content stay exactly as the conflict left them, and the
        // dropped edit is not a clean save, so the beat must not claim it is.
        setSaveError("This report changed elsewhere. A later edit was not saved.")
        markDirty(tabKey({ kind: "report", reportId: meta.id, projectId: meta.project_id }))
        return false
      }
      try {
        // The token, read fresh here rather than off the `meta` this save was
        // queued with, this save sat behind another one in `chain`, and by
        // the time it actually runs that earlier save may have already
        // landed and moved `current.current.updated_at` on. Sending the
        // stale, pre-queue token would 409 this save against the app's own
        // just-completed one and wipe whatever the user typed in between.
        const token = current.current?.updated_at ?? meta.updated_at
        const saved = await saveRef.current.mutateAsync({
          id: meta.id,
          body: { updated_at: token, name: meta.name, markdown },
        })
        // Keep the local metadata, a rename may have landed since, take the new token.
        const latest = current.current
        if (latest && latest.id === saved.id)
          apply({ ...latest, updated_at: saved.updated_at, markdown })
        setSaveError(null)
        if (!draftOpen.current) clearStash(meta.id)
        clearDirty(tabKey({ kind: "report", reportId: meta.id, projectId: meta.project_id }))
        return true
      } catch (thrown) {
        if (thrown instanceof ReportConflictError && thrown.current) {
          conflictGen.current += 1
          const server = thrown.current
          const latest = current.current
          // The edit that lost the race is not thrown away, it stashes exactly
          // like a failed save, so reopening the tab can still recover it. What
          // is on screen adopts the server's copy right away, so it never lags
          // behind what the server actually holds. The stash carries the
          // server's own token, not the one the rejected write was based on,
          // a save from the restored draft has to land against what the
          // server actually holds now, or it would just 409 again forever.
          // Read fresh, not the `markdown` this save was queued with: a
          // keystroke typed while the PUT above was in flight lives only in
          // the editor, and `setContent` below is about to overwrite it with
          // the server's copy, so it has to be captured before that happens.
          const liveEditor = editorRef.current
          const currentMarkdown =
            liveEditor && !liveEditor.isDestroyed ? editorMarkdown(liveEditor) : markdown
          // Disarm the debounce a keystroke during the in-flight save may
          // have re-armed: the editor content it would have sent is already
          // gone (folded into the stash above, then overwritten below), so
          // letting it fire would just replay the adopted copy as a save and
          // wipe this stash on its own success path.
          if (timer.current) {
            clearTimeout(timer.current)
            timer.current = null
          }
          pending.current = false
          if (latest) {
            stashDraft(meta.id, {
              report: { ...latest, markdown: currentMarkdown, updated_at: server.updated_at },
            })
          }
          apply(server)
          if (liveEditor && !liveEditor.isDestroyed) {
            liveEditor.commands.setContent(server.markdown, {
              contentType: "markdown",
              emitUpdate: false,
            })
          }
          setSaveError(null)
          markDirty(tabKey({ kind: "report", reportId: server.id, projectId: server.project_id }))
          toast.warning("This report was changed elsewhere — reloaded the newer version.", {
            action: {
              label: "Copy my version",
              onClick: () => void copyToClipboard(currentMarkdown),
            },
          })
          return false
        }
        // This branch runs even after the tab unmounted, which is what makes the
        // stash sufficient, every path that can lose edits comes through here.
        const message = thrown instanceof Error ? thrown.message : String(thrown)
        setSaveError(message)
        const latest = current.current
        if (latest) stashDraft(meta.id, { report: { ...latest, markdown } })
        markDirty(tabKey({ kind: "report", reportId: meta.id, projectId: meta.project_id }))
        // The report's place in its project workspace, so the recovery works from
        // anywhere in the app.
        const target = tabHref({ kind: "report", reportId: meta.id, projectId: meta.project_id })
        // One id, so a burst of failing debounced saves updates a single toast. The
        // action is what makes a failure the user has already navigated away from
        // recoverable at all.
        toast.error(`Could not save report — ${message}`, {
          id: `report-save-${meta.id}`,
          action: { label: "Open report", onClick: () => navigate(target) },
        })
        return false
      }
    },
    [apply, navigate],
  )

  // One save at a time, so the next one always sees the token the last one got.
  // Also doubles as the last known save outcome: nothing pending resolves the
  // way the previous send left it (`true` before any save has ever run).
  // `timer`/`pending` are hoisted above `send`, declared with `saveRef` above.
  const chain = useRef<Promise<boolean>>(Promise.resolve(true))

  const flush = useCallback((): Promise<boolean> => {
    if (!pending.current) return chain.current
    pending.current = false
    if (timer.current) clearTimeout(timer.current)
    const meta = current.current
    const liveEditor = editorRef.current
    if (!meta?.id || !liveEditor) return chain.current
    const markdown = editorMarkdown(liveEditor)
    const generation = conflictGen.current
    // `send` never throws, it catches everything itself, so `chain` never
    // rejects and a second, onRejected callback here would be dead code.
    chain.current = chain.current.then(() => send(meta, markdown, generation))
    return chain.current
  }, [send])

  // Read by the beforeunload effect below, whose own dependency array can't
  // see `pending` (a ref) change on its own, bumping this state is what
  // makes that effect re-evaluate and arm the moment a save is pending,
  // rather than only once one has already failed.
  const [pendingTick, setPendingTick] = useState(0)

  const schedule = useCallback(() => {
    if (!current.current?.id) return
    // Only on the rising edge, every keystroke re-arms the debounce timer,
    // but re-rendering (and rebinding the beforeunload listener) for each one
    // would be wasted work the guard doesn't need.
    if (!pending.current) setPendingTick((t) => t + 1)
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

  const rename = useCallback(
    (name: string) => patchMeta((report) => ({ ...report, name })),
    [patchMeta],
  )

  // Seed on arrival, by identity rather than by value, the server's own copy
  // of the report already being edited must not clobber the draft mid-edit.
  // Creation is deliberately its own effect, with no cleanup tied to
  // `[fetched]`, a save's `qc.setQueryData` hands `useReport` a new object
  // for the same report, and an effect's cleanup runs on every dependency
  // change, not only on unmount, a cleanup here would destroy a perfectly
  // live editor out from under the page on every successful save. Destruction
  // lives in the next effect instead, which depends on nothing and so only
  // ever runs once, on the real unmount.
  const seeded = useRef<string | null>(null)
  // The exact `fetched` reference the seed effect (or a prior idle adoption)
  // has already consumed, so the idle-adoption effect below only ever acts
  // on a genuine *later* refetch, never on the object the seed pass itself
  // just handled.
  const handledFetch = useRef<ReportResponse | null>(null)
  useEffect(() => {
    if (!fetched || seeded.current === fetched.id) return
    seeded.current = fetched.id

    // The fetched copy always seeds, a failed-save stash is only offered as a banner.
    apply(fetched)
    handledFetch.current = fetched
    const stashed = peekStash(fetched.id)
    if (stashed) {
      draftOpen.current = true
      setStashedMarkdown(stashed.report.markdown)
    }

    const created = newReportEditor({
      content: fetched.markdown,
      editable: canEdit(fetched.effective_role),
      placeholder: PLACEHOLDER,
      slashMenu: true,
      atPicker: { getItems: () => atItemsRef.current },
      projectId: fetched.project_id,
      getReportName: () => current.current?.name,
      getReportSlug: () => current.current?.slug,
      onUpdate: () => schedule(),
    })
    editorRef.current = created
    setEditor(created)
    // ProseMirror measures the DOM, which jsdom does not do, so tests drive
    // edits through the editor's own transaction API instead of simulated
    // typing, the same seam the CodeMirror editor this replaces exposed.
    if (import.meta.env.MODE === "test") {
      ;(globalThis as Record<string, unknown>).__reportEditor = created
    }
    // Runs once per report arrival (guarded by `seeded` above), not per render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetched])

  // Adopt a newer server copy that arrives idle — an assistant save invalidates
  // this report's query and the refetch lands here. Quieter than the conflict
  // path in `send`: no toast, no stash, no `conflictGen` bump, since nothing of
  // the user's was at risk. `emitUpdate: false` means `setContent` fires no
  // `onUpdate`, so this arms no save, exactly the "adoption arms no save"
  // requirement.
  //
  // Compared by "newer than", not merely "different from": `send`'s conflict
  // branch adopts the server's copy straight into `current.current` without
  // touching the `useReport` query cache, so right after a conflict `fetched`
  // (the cache, still holding what was on screen before the conflict) is
  // *older* than `current.current`, not equal to it. A plain inequality check
  // would read that as a fresher copy and clobber the just-adopted content
  // with what the conflict already superseded, the moment `save.isPending`
  // flips (it, not `fetched`, is what changed on this hook's own commit).
  // `updated_at` is an ISO-8601 timestamp, so lexicographic order is
  // chronological order.
  //
  // Any save in progress or standing in error takes priority: the fetch is
  // simply ignored and the next save goes through the existing 409 path in
  // `send`, which stashes the user's edit and adopts the server copy with a
  // toast. The guard also makes this effect loop-safe: `apply(fetched)` sets
  // `current.current.updated_at` to the token just adopted, so the identical
  // condition is false on the re-run this effect's own `apply` triggers.
  //
  // `handledFetch` skips the seed pass: the seed effect already adopted this
  // exact `fetched` reference, and a *later* refetch is a new object, so it
  // gets through. A stash that merely survives a resolved conflict (`send`'s
  // 409 branch clears `saveError` but leaves the stash until a later
  // successful save, an explicit discard, or deletion) does not block it.
  useEffect(() => {
    if (!fetched || seeded.current !== fetched.id) return
    if (fetched === handledFetch.current) return
    if (!(fetched.updated_at > (current.current?.updated_at ?? ""))) return
    if (pending.current || save.isPending || saveError) return
    apply(fetched)
    handledFetch.current = fetched
    const liveEditor = editorRef.current
    if (liveEditor && !liveEditor.isDestroyed) {
      liveEditor.commands.setContent(fetched.markdown, {
        contentType: "markdown",
        emitUpdate: false,
      })
    }
  }, [fetched, save.isPending, saveError, apply])

  // The role can only be read once the report has loaded, keep the live
  // editor in step if a stale role were ever replaced by a fresher fetch.
  // `setEditable`'s second argument has to be false, left at its default it
  // emits its own `update` (regardless of whether editable actually changed),
  // which arms a save through the exact same `onUpdate` a keystroke does,
  // and since every successful save's own `apply()` changes `meta`, that
  // save would re-run this effect, which would emit again, forever. A viewer
  // would 403 in the same loop, permanently stuck dirty.
  useEffect(() => {
    if (!meta) return
    editorRef.current?.setEditable(canEdit(meta.effective_role), false)
  }, [meta])

  // Closing the tab right after an edit must not drop the debounced save.
  // Declared (and so cleaned up) before the destroy effect below, React runs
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
  // work that exists nowhere else. Warn rather than lose it silently. Also
  // arms while a save is merely pending (not yet failed, or not yet sent at
  // all), `pendingTick` is what makes this effect re-run for that, since
  // `pending` itself is a ref the dependency array can't see change.
  useEffect(() => {
    if (saveState !== "error" && !pending.current) return
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      void flush()
      e.preventDefault()
    }
    window.addEventListener("beforeunload", onBeforeUnload)
    return () => window.removeEventListener("beforeunload", onBeforeUnload)
  }, [saveState, flush, pendingTick])

  const restoreDraft = useCallback(() => {
    const id = current.current?.id
    const liveEditor = editorRef.current
    // Apply the draft the banner offered, not whatever the stash holds now.
    if (stashedMarkdown !== null && liveEditor && !liveEditor.isDestroyed) {
      // emitUpdate arms the debounced save, which runs under the fetched token.
      liveEditor.commands.setContent(stashedMarkdown, { contentType: "markdown", emitUpdate: true })
    }
    if (id) clearStash(id)
    draftOpen.current = false
    setStashedMarkdown(null)
  }, [stashedMarkdown])

  const discardDraft = useCallback(() => {
    const id = current.current?.id
    if (id) clearStash(id)
    draftOpen.current = false
    setStashedMarkdown(null)
  }, [])

  const draft =
    stashedMarkdown === null
      ? null
      : { markdown: stashedMarkdown, restore: restoreDraft, discard: discardDraft }

  const retry = useCallback(() => {
    pending.current = true
    void flush()
  }, [flush])

  return { report: meta, editor, saveState, saveError, retry, rename, flush, draft }
}
