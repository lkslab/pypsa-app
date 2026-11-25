import { KINDS } from "./kinds"
import type { FieldDef, SectionDef } from "./types"

const SECTION_IDS = Object.values(KINDS).flatMap((k) =>
  (k.sections as readonly SectionDef[]).map((s) => s.id),
)

/** A raw value the field accepts that differs from its default and is not empty. */
export const nonDefault = (f: FieldDef): string => {
  const base = f.codec.format(f.default)
  const found = ["0", "1", "1x", "changed", "1.000,2.000,3.0", "a:0.50", ...SECTION_IDS].find(
    (c) => {
      const parsed = f.codec.parse(c)
      return parsed !== null && f.codec.format(parsed) !== base
    },
  )
  if (found === undefined) throw new Error(`no non-default probe for ${f.name}`)
  return found
}
