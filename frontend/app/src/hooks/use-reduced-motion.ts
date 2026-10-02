import * as React from "react"

const QUERY = "(prefers-reduced-motion: reduce)"

function subscribe(onChange: () => void) {
  const mql = window.matchMedia(QUERY)
  mql.addEventListener("change", onChange)
  return () => mql.removeEventListener("change", onChange)
}

/** Whether the OS asks for reduced motion, following later changes. */
export function useReducedMotion() {
  return React.useSyncExternalStore(subscribe, () => window.matchMedia(QUERY).matches)
}
