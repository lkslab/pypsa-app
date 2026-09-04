/** Workflow errors arrive as strings or objects; render something readable, never "[object Object]". */
export function errorLine(e: unknown): string {
  if (typeof e === "string") return e
  if (e && typeof e === "object") {
    const msg = (e as { message?: unknown }).message
    if (typeof msg === "string" && msg.trim()) return msg
    return JSON.stringify(e, null, 2)
  }
  return String(e)
}
