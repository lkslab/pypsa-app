/**
 * Query-key factories, one per cache-key shape used across lib/api/queries/*.
 * Every hook gets its key from here instead of writing the array inline, so a
 * key's shape is defined exactly once.
 */

export interface SessionFilters {
  batch?: string
  status?: string
}

export const keys = {
  sessions: (filters: SessionFilters = {}) => ["sessions", filters],
  session: (id: string) => ["session", id],
  turns: (id: string) => ["session", id, "turns"],
  spans: (id: string, messageId: string) => ["session", id, "turns", messageId, "spans"],
  span: (spanId: string) => ["span", spanId],
  prompt: (id: string, messageId: string) => ["session", id, "turns", messageId, "prompt"],
  promptDiff: (a: string, b: string) => ["prompt-diff", a, b],
  messages: (id: string) => ["session", id, "messages"],
  artifacts: (id: string) => ["session", id, "artifacts"],
  runs: (id: string) => ["session", id, "runs"],
  figures: (id: string) => ["session", id, "figures"],
  projects: () => ["projects"],
  models: () => ["models"],
  personas: () => ["personas"],
  triggers: () => ["triggers"],
  batches: () => ["batches"],
  settings: () => ["settings"],
  prAccess: () => ["pr-access"],
}
