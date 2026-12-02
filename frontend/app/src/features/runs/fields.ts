import { oneOf, text } from "@/workspace/field-codecs"
import type { FieldCodec } from "@/workspace/field-codecs"
import type { FieldDef } from "@/workspace"

const RUN_SECTIONS = [
  "",
  "overview",
  "inputs",
  "compare",
  "execution",
  "outputs",
  "config",
] as const
const sections = oneOf(RUN_SECTIONS)

/** The section field's codec: the retired Jobs tab's `jobs` id resolves to Execution, which absorbed it. */
export const runSection: FieldCodec<(typeof RUN_SECTIONS)[number]> = {
  parse: (raw) => sections.parse(raw === "jobs" ? "execution" : raw),
  format: sections.format,
}

/** An empty section means follow the entity, which `defaultSection` decides from the run's status. */
export const RUN_FIELDS = [
  {
    name: "section",
    default: "",
    history: "replace",
    codec: runSection,
  },
] as const satisfies readonly FieldDef[]

export const JOB_FIELDS = [
  { name: "job", default: "", history: "replace", codec: text },
] as const satisfies readonly FieldDef[]
