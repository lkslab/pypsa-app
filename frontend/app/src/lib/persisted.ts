import type { PersistOptions } from "zustand/middleware"

export const isRecord = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v)

/**
 * Persist options for a store whose stored blob is parsed, never migrated: the
 * parser keeps what the current shape accepts and drops the rest, and the
 * result is merged over the live state. No version, so a blob written under a
 * different one is discarded by zustand.
 */
export function persisted<S, P extends Partial<S>>(
  key: string,
  parse: (raw: unknown) => P,
  partialize: (s: S) => P,
): PersistOptions<S, P> {
  return {
    name: key,
    partialize,
    merge: (raw, current) => ({ ...current, ...parse(raw) }),
  }
}
