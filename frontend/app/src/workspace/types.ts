import type { ComponentType } from "react"
import type { FieldName, TabDescriptor } from "./kinds"

/** One URL-carried per-tab value. A value equal to `default` (or empty) is never stored or emitted. */
export interface FieldDef {
  name: string
  default: string
  /** `push` changes are history entries, `replace` refine the current one. */
  history: "push" | "replace"
}

/** One section a tab kind offers, with the fields it owns and the component filling the pane while it's active. */
export interface SectionDef<E = unknown> {
  id: string
  label: string
  fields: readonly FieldDef[]
  component: ComponentType<{ entity: E }>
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
  decodeId(raw: string): D | null
  fields: readonly FieldDef[]
  /** Each section owns its fields. */
  sections: readonly SectionDef<E>[]
  defaultSection(entity: E): string
  content: ComponentType
  Icon: ComponentType<{ className?: string }>
  useName(desc: D, projectId: string): string | undefined
  Glyph?: ComponentType<{ desc: D }>
  pins: boolean
  references: boolean
}

/** A scratch write: a partial object merged into the slot, or a function of the slot as it is at call time. */
export type ScratchPatch<T = Record<string, unknown>> = Partial<T> | ((current: Partial<T>) => Partial<T>)

/** Per-tab state: `fields` mirror the URL (absent means the default), `scratch` lives only in the store, one slot per section id. */
export interface TabState {
  fields: Partial<Record<FieldName, string>>
  scratch: Partial<Record<string, unknown>>
}

export interface TabEntry {
  key: string
  desc: TabDescriptor
  state: TabState
}
