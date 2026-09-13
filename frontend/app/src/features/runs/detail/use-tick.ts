import { useEffect, useState } from "react"

/**
 * Forces a re-render every second while `active`, so a duration display
 * reading the wall clock (rather than a value the query returns) counts up
 * live instead of only moving when its data happens to change.
 */
export function useTick(active: boolean): void {
  const [, tick] = useState(0)
  useEffect(() => {
    if (!active) return
    const t = setInterval(() => tick((n) => n + 1), 1000)
    return () => clearInterval(t)
  }, [active])
}
