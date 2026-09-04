/**
 * Report edits that failed to save, held so reopening the tab brings them back.
 *
 * Report tabs unmount when the user switches tabs, not only when they close one,
 * so a failed save would otherwise take the edits with it. The stash is written
 * on failure only, never touched on the happy path, and lives in memory only,
 * keeping use-report.ts's promise that no stale layout resurfaces in one
 * browser and nowhere else. A refresh does lose it.
 */
import type { ReportResponse } from "./blocks"

interface StashedDraft {
  report: ReportResponse
  /** Why the save failed, so the reopened tab can say so. */
  error: string
}

const stash = new Map<string, StashedDraft>()

export const stashDraft = (id: string, draft: StashedDraft) => {
  if (id) stash.set(id, draft)
}

/** Read without consuming, so seeding can re-read it on every remount until a save lands. */
export const peekStash = (id: string): StashedDraft | undefined => stash.get(id)

export const takeStash = (id: string): StashedDraft | undefined => {
  const found = stash.get(id)
  stash.delete(id)
  return found
}

export const clearStash = (id: string) => {
  stash.delete(id)
}
