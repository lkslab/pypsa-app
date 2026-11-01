import { oneOf, text } from "@/workspace/field-codecs"
import type { FieldDef } from "@/workspace"

/** The network tab's own fields: which section, and the table component and row it shows. */
export const NETWORK_FIELDS = [
  { name: "component", default: "", history: "replace", codec: text },
  { name: "row", default: "", history: "replace", codec: text },
  { name: "section", default: "map", history: "replace", codec: oneOf(["map", "tables"]) },
] as const satisfies readonly FieldDef[]
