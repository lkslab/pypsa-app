/**
 * Report edits that failed to save, held so reopening the tab brings them back.
 *
 * Report tabs unmount when the user switches tabs, not only when they close one,
 * so a failed save would otherwise take the edits with it. The stash is written
 * on failure only — the happy path never touches it — and lives in memory, which
 * keeps the module docstring's promise in use-report-doc.ts that no stale layout
 * can resurface in one browser and nowhere else. A refresh does lose it.
 */
import type { ReportResponse } from "@/lib/api/client"

interface StashedDraft {
  report: ReportResponse
  /** Why the save failed, so the reopened tab can say so. */
  error: string
}

const stash = new Map<string, StashedDraft>()

export const stashDraft = (id: string, draft: StashedDraft) => {
  if (id) stash.set(id, draft)
}

/** Read without consuming — seeding re-reads it on every remount until a save lands. */
export const peekStash = (id: string): StashedDraft | undefined => stash.get(id)

export const takeStash = (id: string): StashedDraft | undefined => {
  const found = stash.get(id)
  stash.delete(id)
  return found
}

export const clearStash = (id: string) => {
  stash.delete(id)
}
