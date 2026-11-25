import { oneOf, text } from "@/workspace/field-codecs"
import type { FieldDef } from "@/workspace"

/** An empty section means follow the entity, which `defaultSection` decides from the run's status. */
export const RUN_FIELDS = [
  {
    name: "section",
    default: "",
    history: "replace",
    codec: oneOf(["", "overview", "inputs", "compare", "jobs", "execution", "outputs", "config"]),
  },
] as const satisfies readonly FieldDef[]

export const JOB_FIELDS = [
  { name: "job", default: "", history: "replace", codec: text },
] as const satisfies readonly FieldDef[]
