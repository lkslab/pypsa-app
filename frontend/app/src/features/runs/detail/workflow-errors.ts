/** Workflow errors arrive as strings or objects, so render something readable instead of the default [object Object]. */
export function errorLine(e: unknown): string {
  if (typeof e === "string") return e
  if (e && typeof e === "object") {
    const msg = (e as { message?: unknown }).message
    if (typeof msg === "string" && msg.trim()) return msg
    return JSON.stringify(e, null, 2)
  }
  return String(e)
}
