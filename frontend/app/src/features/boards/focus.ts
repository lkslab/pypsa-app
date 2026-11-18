/**
 * One-shot board focus: a chat card asks a scope's board to scroll to an entry and ring it.
 * The request waits in the store until a view for that scope consumes it.
 */
import { useCallback } from "react"
import { create } from "zustand"
import type { ScopeKind } from "@/lib/api/types"

export const boardScopeKey = (kind: ScopeKind, id: string) => `${kind}:${id}`

interface FocusState {
  pending: Record<string, string>
  request: (scope: string, entryId: string) => void
  consume: (scope: string, entryId: string) => void
}

const useFocusStore = create<FocusState>((set) => ({
  pending: {},
  request: (scope, entryId) => set((s) => ({ pending: { ...s.pending, [scope]: entryId } })),
  consume: (scope, entryId) =>
    set((s) => {
      if (s.pending[scope] !== entryId) return s
      const { [scope]: _taken, ...rest } = s.pending
      return { pending: rest }
    }),
}))

/** Ask the board at `scope` ("kind:id") to focus `entryId`. */
export function requestBoardFocus(scope: string, entryId: string): void {
  useFocusStore.getState().request(scope, entryId)
}

/** The entry id waiting for this scope, and the call that marks it handled. */
export function useConsumeBoardFocus(scope: string): {
  entryId: string | undefined
  consume: () => void
} {
  const entryId = useFocusStore((s) => s.pending[scope])
  const take = useFocusStore((s) => s.consume)
  const consume = useCallback(() => {
    if (entryId !== undefined) take(scope, entryId)
  }, [take, scope, entryId])
  return { entryId, consume }
}
