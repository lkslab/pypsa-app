import type { QueryClient } from "@tanstack/react-query"
import type { ComponentType, ReactNode } from "react"
import type { FieldCodec } from "./field-codecs"
import type { FieldName, ScratchSection, TabDescriptor, TabKindId } from "./kinds"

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
export interface SectionDef<
  E = unknown,
  S extends Record<string, unknown> = Record<string, unknown>,
> {
  id: string
  label: string
  /** Label of the dot flagging new off-screen content in this section, absent if it never flags. */
  unseenLabel?: string
  fields: readonly FieldDef[]
  /** Absent for a section with no store-only state, which then gets no slot. */
  scratch?: ScratchDef<S>
  component: ComponentType<{ entity: E }>
}

/** Which project an artifact belongs to, as its own endpoint says. A 404 throws to the tab boundary. */
export interface Owner {
  projectId: string | undefined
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
  /** The app's client, for actions that write the cache. */
  queryClient: QueryClient
}

/** One kind's list for the active project. `unavailable` hides the category (runs off). */
export interface ExplorerList<T, S = undefined> {
  items?: readonly T[]
  unavailable?: boolean
  /** Extra data `groupsOf` builds its groups from. */
  groupSource?: S
}

/** One group of rows in a kind's explorer section. */
export interface ExplorerGroupSpec {
  id: string
  label: string
  /** A foldable group renders a header that folds its rows; others render a plain heading. */
  foldable: boolean
  defaultFolded: boolean
  note?: string
  title?: string
  icon?: ReactNode
  menu?: RowMenuItem[]
  attention?: boolean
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
  /** A group id, see `ExplorerKind.groupsOf`. */
  group?: string
  /** Folds under "N more" inside a foldable group. */
  minor?: boolean
  attention?: boolean
  links: readonly LinkRef[]
  trailing?: ReactNode
}

/** How a kind lists itself in the explorer and the palette. */
export interface ExplorerKind<T, S = undefined> {
  label: string
  order: number
  empty?: string
  useList(projectId: string | undefined): ExplorerList<T, S>
  /** Ordered group specs for the rows; null while they cannot be built yet. */
  groupsOf?(
    items: readonly T[],
    source: S | undefined,
    ctx: ExplorerCtx,
  ): ExplorerGroupSpec[] | null
  rowOf(item: T, projectId: string): ExplorerRowSpec
  actions(item: T, ctx: ExplorerCtx): RowMenuItem[]
  categoryActions(ctx: ExplorerCtx): RowMenuItem[]
}

/** Everything the workspace engine needs to know about one kind of tab. */
export interface TabKind<
  D extends { kind: string } = { kind: string },
  E = unknown,
  T = unknown,
  S = unknown,
> {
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
  /** The artifact's owning project. Unknown while loading. */
  useOwner(desc: D): Owner
  Glyph?: ComponentType<{ desc: D }>
  /** Mounted once per open tab, even inactive, to feed the attention store. */
  Watch?: ComponentType<{ desc: D }>
  explorer?: ExplorerKind<T, S>
  references: boolean
}

/** A scratch write: a partial object merged into the slot, or a function of the slot as it is at call time. */
export type ScratchPatch<T = Record<string, unknown>> =
  | Partial<T>
  | ((current: Partial<T>) => Partial<T>)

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
