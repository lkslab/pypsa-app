import type { FieldDef } from "@/workspace"

/** The map lens' URL-carried state; the boolean toggles carry "1"/"0" against their default. */
export const MAP_FIELDS = [
  { name: "carrier", default: "", history: "push" },
  { name: "size", default: "", history: "push" },
  { name: "buscolor", default: "", history: "push" },
  { name: "width", default: "", history: "push" },
  { name: "branchcolor", default: "", history: "push" },
  { name: "buscmap", default: "", history: "push" },
  { name: "branchcmap", default: "", history: "push" },
  { name: "flow", default: "1", history: "push" },
  { name: "pie", default: "1", history: "push" },
  { name: "split", default: "0", history: "push" },
  { name: "scale", default: "1", history: "push" },
  { name: "t", default: "", history: "replace" },
] as const satisfies readonly FieldDef[]
