import { MAP_KIND, type MapDescriptor } from "@/features/layers/kind"
import { NETWORK_KIND, type NetworkDescriptor } from "@/features/networks/kind"
import { REPORT_KIND, type ReportDescriptor } from "@/features/reports/kind"
import { RUN_KIND, type RunDescriptor } from "@/features/runs/kind"
import type { FieldCodec } from "./field-codecs"
import type { FieldDef, TabKind } from "./types"

export const KINDS = {
  map: MAP_KIND,
  network: NETWORK_KIND,
  report: REPORT_KIND,
  run: RUN_KIND,
} as const

/** Named from the descriptor types, not derived from `KINDS`, which would be circular. */
export type TabDescriptor = MapDescriptor | NetworkDescriptor | ReportDescriptor | RunDescriptor

export type TabKindId = TabDescriptor["kind"]

/** The descriptor shape of one kind. */
export type DescriptorOf<K extends TabKindId> = Extract<TabDescriptor, { kind: K }>

type Kinds = (typeof KINDS)[TabKindId]
type SectionFields<K> = K extends { sections: readonly (infer S)[] }
  ? S extends { fields: readonly (infer F)[] }
    ? F
    : never
  : never
type KindFields<K> = K extends { fields: readonly (infer F)[] } ? F : never

/** Every field name any kind or section declares. */
export type FieldName = KindFields<Kinds> | SectionFields<Kinds> extends infer F
  ? F extends { name: infer N extends string }
    ? N
    : never
  : never

type FieldOf<N extends string> = Extract<KindFields<Kinds> | SectionFields<Kinds>, { name: N }>

/** The value type of a field, inferred from its codec (the default is `as const`-narrowed to a literal). */
export type FieldValue<N extends FieldName> =
  FieldOf<N> extends { codec: FieldCodec<infer T> } ? T : never

type KindSections<K> = K extends { sections: readonly (infer S)[] } ? S : never
type ScratchSections = Extract<KindSections<Kinds>, { scratch: unknown }>

/** The ids of the sections that declare scratch. */
export type ScratchSection = ScratchSections extends infer S
  ? S extends { id: infer I extends string }
    ? I
    : never
  : never

/** The scratch type of one section, from its declared `initial`. */
export type ScratchOf<S extends ScratchSection> =
  Extract<ScratchSections, { id: S }> extends { scratch: { initial: infer T } } ? T : never

export function kindOf(desc: TabDescriptor): TabKind {
  return KINDS[desc.kind] as unknown as TabKind
}

/** Kind-owned fields, then each section's in order. */
export function allFields(kind: TabKind): readonly FieldDef[] {
  return [...kind.fields, ...kind.sections.flatMap((s) => s.fields)]
}

export function fieldOf(kind: TabKind, name: string): FieldDef | undefined {
  return allFields(kind).find((f) => f.name === name)
}
