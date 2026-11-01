import type { ComponentType, ReactNode } from "react"
import type { FieldName, TabDescriptor, TabKindId } from "./kinds"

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

/** Which project an artifact belongs to, as its own endpoint says. `missing` is a 404. */
export interface Owner {
  projectId: string | undefined
  missing: boolean
}

/** An edge between two artifacts in the explorer's link index. A network's id is its record path. */
export interface LinkRef {
  kind: TabKindId
  id: string
}

export interface RowMenuItem {
  label: string
  icon: ComponentType<{ className?: string }>
  destructive?: boolean
  onSelect: () => void
}

/** What a kind's explorer actions may use. `open` is the shell's door: kinds import this module as types only. */
export interface ExplorerCtx {
  projectId: string
  canEdit: boolean
  open(desc: TabDescriptor): void
}

/** One kind's list for the active project. `unavailable` hides the category (runs off). */
export interface ExplorerList<T> {
  items?: readonly T[]
  isError: boolean
  unavailable?: boolean
}

export interface ExplorerRowSpec {
  desc: TabDescriptor
  label: string
  icon: ReactNode
  /** `active` badges the category, `failed` turns it red. */
  status?: "active" | "failed"
  /** Subtitle of a row that cannot open. */
  note?: string
  /** Tooltip of the row; defaults to the label. */
  title?: string
  group?: string
  links: readonly LinkRef[]
  trailing?: ReactNode
}

/** How a kind lists itself in the explorer and the palette. */
export interface ExplorerKind<T> {
  label: string
  order: number
  empty?: string
  useList(projectId: string | undefined): ExplorerList<T>
  rowOf(item: T, projectId: string): ExplorerRowSpec
  actions(item: T, ctx: ExplorerCtx): RowMenuItem[]
  categoryActions(ctx: ExplorerCtx): RowMenuItem[]
}

/** Everything the workspace engine needs to know about one kind of tab. */
export interface TabKind<D extends { kind: string } = { kind: string }, E = unknown, T = unknown> {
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
  explorer?: ExplorerKind<T>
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
