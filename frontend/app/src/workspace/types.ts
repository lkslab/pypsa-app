import type { ComponentType } from "react"
import type { FieldCodec } from "./field-codecs"
import type { FieldName, ScratchSection, TabDescriptor } from "./kinds"

/** One URL-carried per-tab value. */
export interface FieldDef<T = unknown> {
  name: string
  default: T
  /** `push` changes are history entries, `replace` refine the current one. */
  history: "push" | "replace"
  codec: FieldCodec<T>
}

/** A section's store-only state: its starting value and how a persisted value is rebuilt, null dropping the slot. */
export interface ScratchDef<T extends Record<string, unknown>> {
  initial: T
  parse(raw: unknown): T | null
}

/** One section a tab kind offers, with the fields it owns and the component filling the pane while it's active. */
export interface SectionDef<E = unknown, S extends Record<string, unknown> = Record<string, unknown>> {
  id: string
  label: string
  fields: readonly FieldDef[]
  /** Absent for a section with no store-only state, which then gets no slot. */
  scratch?: ScratchDef<S>
  component: ComponentType<{ entity: E }>
}

/** Which project an artifact belongs to, as its own endpoint says. `missing` is a 404. */
export interface Owner {
  projectId: string | undefined
  missing: boolean
}

/** Everything the workspace engine needs to know about one kind of tab. */
export interface TabKind<D extends { kind: string } = { kind: string }, E = unknown> {
  id: D["kind"]
  segment: string
  isDescriptor(v: unknown): v is D
  /** Identity inside the tab key. */
  key(desc: D): string
  /** The URL after the segment. */
  encodeId(desc: D): string
  decodeId(raw: string, projectId: string): D | null
  fields: readonly FieldDef[]
  /** Each section owns its fields. */
  sections: readonly SectionDef<E>[]
  defaultSection(entity: E): string
  content: ComponentType
  Icon: ComponentType<{ className?: string }>
  useName(desc: D): string | undefined
  /** The artifact's owning project. Unknown (undefined, not missing) while loading or on a non-404 error. */
  useOwner(desc: D): Owner
  Glyph?: ComponentType<{ desc: D }>
  pins: boolean
  references: boolean
}

/** A scratch write: a partial object merged into the slot, or a function of the slot as it is at call time. */
export type ScratchPatch<T = Record<string, unknown>> = Partial<T> | ((current: Partial<T>) => Partial<T>)

/** Per-tab state: `fields` mirror the URL (absent means the default), `scratch` lives only in the store, one slot per section id. */
export interface TabState {
  fields: Partial<Record<FieldName, string>>
  scratch: Partial<Record<ScratchSection, unknown>>
}

export interface TabEntry {
  key: string
  desc: TabDescriptor
  state: TabState
}
