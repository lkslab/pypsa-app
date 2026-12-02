/**
 * Pure id-shaping helpers for a catalogue of provider-qualified model ids
 * (e.g. `openai/gpt-4o`), used by the models panel's grouping and the chat
 * picker's disambiguation.
 */
import type { ModelManagement } from "@/stores/auth"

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
  for (const [id, segs] of segments) {
    let k = 1
    while (
      k < segs.length &&
      ids.some((other) => other !== id && suffix(segments.get(other)!, k) === suffix(segs, k))
    ) {
      k++
    }
    result[id] = suffix(segs, k)
  }
  return result
}

export type ModelsTarget =
  | { kind: "dialog"; section: "assistant-model" }
  | { kind: "link"; to: "/admin/models" }

/**
 * Where "Manage models…" goes. The settings dialog opens at Assistant model,
 * the admin page links to the admin models tab.
 */
export function modelsTarget(modelManagement: NonNullable<ModelManagement>): ModelsTarget {
  return modelManagement === "settings_dialog"
    ? { kind: "dialog", section: "assistant-model" }
    : { kind: "link", to: "/admin/models" }
}
