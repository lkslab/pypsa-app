import { useMemo, useRef } from "react"

/**
 * A stored partial merged over its defaults. The defaults are captured on the
 * first render, so passing a fresh object literal every render is safe.
 */
export function useStoredDefaults<T extends Record<string, unknown>>(
  stored: Partial<T> | undefined,
  initial: T,
): T {
  const initialRef = useRef(initial)
  return useMemo(() => ({ ...initialRef.current, ...stored }) as T, [stored])
}
