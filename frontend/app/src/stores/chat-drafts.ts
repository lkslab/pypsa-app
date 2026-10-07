/**
 * Unsent composer text, held so switching session or project and back brings it
 * back.
 *
 * The composers write through on every change rather than at unmount, so a keyed
 * remount reads the same source whether or not the old pane's cleanup ran. Memory
 * only: a refresh loses the draft, which is accepted.
 */
const stash = new Map<string, string>()

export const sessionDraftKey = (sessionId: string) => `session:${sessionId}`
export const newChatDraftKey = (projectId: string) => `new:${projectId}`

export const peekChatDraft = (key: string): string | undefined => stash.get(key)

/** An empty text deletes the entry. */
export const stashChatDraft = (key: string, text: string) => {
  if (text) stash.set(key, text)
  else stash.delete(key)
}

export const clearChatDraft = (key: string) => {
  stash.delete(key)
}
