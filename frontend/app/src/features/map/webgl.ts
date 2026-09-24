/**
 * One probe for whether this browser can hand out a WebGL2 context, which
 * maplibre-gl requires to construct a map at all. A browser with graphics
 * acceleration off (Chrome after a GPU-process crash, a locked-down VM)
 * returns no context, and maplibre then throws from its constructor, which
 * would otherwise take the whole network tab down through the shell's error
 * boundary. Memoised, since the answer never changes within a page's lifetime.
 */
let cached: boolean | null = null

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
