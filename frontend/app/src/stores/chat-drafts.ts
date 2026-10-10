/**
 * Unsent composer text, kept in memory so switching session or project and back
 * restores it. Composers write on every change, not at unmount.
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
