import { flag, text } from "@/workspace/field-codecs"
import { isBoolean, isOneOf, isString, isStringList, shape } from "@/workspace/scratch"
import type { FieldDef } from "@/workspace"
import type { MapMode } from "./selection"
import type { Basemap } from "./palette"

/** The map lens' URL-carried state. */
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
] as const satisfies readonly FieldDef[]

/** The map lens' store-only state. An empty `basemap` follows the app theme. */
export const MAP_SCRATCH = shape(
  {
    selection: [] as string[],
    mode: "pan" as MapMode,
    hidden: [] as string[],
    basemap: "" as Basemap | "",
    branch: "",
    hiddenCarriers: [] as string[],
    geometry: false,
  },
  {
    selection: isStringList,
    mode: isOneOf(["pan", "lasso"]),
    hidden: isStringList,
    basemap: isOneOf(["light", "dark", "none", ""]),
    branch: isString,
    hiddenCarriers: isStringList,
    geometry: isBoolean,
  },
)
