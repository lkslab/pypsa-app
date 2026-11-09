let cached: boolean | null = null

/** Whether this browser hands out a WebGL2 context, probed once per page since maplibre throws from its constructor without one. */
export function webgl2Available(): boolean {
  if (cached !== null) return cached
  try {
    const canvas = document.createElement("canvas")
    cached = canvas.getContext("webgl2") !== null
  } catch {
    // Some sandboxes throw on getContext rather than returning null.
    cached = false
  }
  return cached
}

/** Test seam: forget the memoised answer. */
export function resetWebgl2Probe(): void {
  cached = null
}
