import { camera, flag, list, text } from "@/workspace/field-codecs"
import { isString, isStringList, shape } from "@/workspace/scratch"
import type { FieldDef } from "@/workspace"

/** The map section's URL-carried state. `hidden` lists branch layer keys (`component:carrier`). */
export const MAP_FIELDS = [
  { name: "carrier", default: "", history: "push", codec: text },
  { name: "size", default: "", history: "push", codec: text },
  { name: "buscolor", default: "", history: "push", codec: text },
  { name: "width", default: "", history: "push", codec: text },
  { name: "branchcolor", default: "", history: "push", codec: text },
  { name: "buscmap", default: "", history: "push", codec: text },
  { name: "branchcmap", default: "", history: "push", codec: text },
  { name: "flow", default: true, history: "push", codec: flag },
  { name: "pie", default: true, history: "push", codec: flag },
  { name: "split", default: false, history: "push", codec: flag },
  { name: "scale", default: "1", history: "push", codec: text },
  { name: "t", default: "", history: "replace", codec: text },
  { name: "v", default: null, history: "replace", codec: camera },
  { name: "hidden", default: [] as string[], history: "push", codec: list() },
  { name: "hiddencarriers", default: [] as string[], history: "push", codec: list() },
  { name: "geometry", default: false, history: "push", codec: flag },
] as const satisfies readonly FieldDef[]

/** The map section's store-only state: the picked locations and the picked branch. */
export const MAP_SCRATCH = shape(
  { selection: [] as string[], branch: "" },
  { selection: isStringList, branch: isString },
)
