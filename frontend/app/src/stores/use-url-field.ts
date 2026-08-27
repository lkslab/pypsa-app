/**
 * One addressable string field of a standalone page, projected to the query
 * string. The counterpart to useTabField for pages with no workspace tab, so a
 * runs lens or section is a shareable address. Writing the fallback drops the
 * param to keep default URLs clean.
 */
import { useCallback } from "react"
import { useSearchParams } from "react-router"

export function useUrlField(
  name: string,
  fallback: string,
  opts?: { push?: boolean },
): readonly [string, (v: string) => void] {
  const [params, setParams] = useSearchParams()
  const value = params.get(name) || fallback
  const push = opts?.push
  const set = useCallback(
    (v: string) => {
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (v && v !== fallback) next.set(name, v)
          else next.delete(name)
          return next
        },
        { replace: !push },
      )
    },
    [setParams, name, fallback, push],
  )
  return [value, set] as const
}
