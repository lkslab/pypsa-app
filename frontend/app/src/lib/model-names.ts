/**
 * Pure id-shaping helpers for a catalogue of provider-qualified model ids
 * (e.g. `openai/gpt-4o`), used by the models panel's grouping and the chat
 * picker's disambiguation.
 */
import type { DeploymentMode } from "@/stores/auth"

/** Everything before the last "/", "" when the id carries no provider prefix. */
export function splitModelId(id: string): { prefix: string; name: string } {
  const i = id.lastIndexOf("/")
  return i === -1 ? { prefix: "", name: id } : { prefix: id.slice(0, i), name: id.slice(i + 1) }
}

/**
 * The shortest right-anchored, whole-segment slice of each id that is
 * unique across the set, falling back to the full id when every segment
 * is shared with another id.
 */
export function shortNames(ids: readonly string[]): Record<string, string> {
  const segments = new Map(ids.map((id) => [id, id.split("/")]))
  const suffix = (segs: string[], k: number) => segs.slice(-k).join("/")

  const result: Record<string, string> = {}
  for (const id of ids) {
    const segs = segments.get(id)
    if (!segs) continue
    let k = 1
    while (
      k < segs.length &&
      ids.some((other) => other !== id && suffix(segments.get(other) ?? [], k) === suffix(segs, k))
    ) {
      k++
    }
    result[id] = suffix(segs, k)
  }
  return result
}

/** Local mode has no Admin section, so "Manage models…" sends an admin to Settings instead. */
export function modelsPath(deploymentMode: DeploymentMode): string {
  return deploymentMode === "local" ? "/settings" : "/admin/models"
}
