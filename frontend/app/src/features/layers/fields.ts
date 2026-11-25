import { camera, flag, list, weights } from "@/workspace/field-codecs"
import type { FieldDef } from "@/workspace"

/** The Map tab's URL state: camera, hidden entry ids, per-layer opacity and the panel. */
export const MAP_TAB_FIELDS = [
  { name: "cam", default: null, history: "replace", codec: camera },
  { name: "off", default: [] as string[], history: "push", codec: list() },
  { name: "alpha", default: {} as Record<string, number>, history: "replace", codec: weights },
  { name: "panel", default: true, history: "push", codec: flag },
] as const satisfies readonly FieldDef[]
