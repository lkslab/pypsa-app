/** The explorer's tree as plain data: lists, pins, folds and links in, sections of rows out. */
import type { QueryClient } from "@tanstack/react-query"
import type { ReactNode } from "react"
import {
  KINDS,
  kindOf,
  tabKey,
  type ExplorerCtx,
  type ExplorerGroupSpec,
  type LinkRef,
  type RowMenuItem,
  type TabDescriptor,
  type TabKind,
  type TabKindId,
} from "@/workspace"
import { buildLinkIndex, rowLinkState, type LinkSource, type RowLink } from "./explorer-links"

/** Kinds that list themselves in the explorer, in display order. */
export const EXPLORER_KINDS: readonly TabKind[] = (Object.values(KINDS) as unknown as TabKind[])
  .filter((k) => k.explorer)
  .sort((a, b) => a.explorer!.order - b.explorer!.order)

export interface KindList {
  kind: TabKindId
  items?: readonly unknown[]
  unavailable?: boolean
  groupSource?: unknown
}

export interface ExplorerInput {
  projectId: string
  lists: readonly KindList[]
  pins: Partial<Record<TabKindId, readonly string[]>>
  foldedKinds: readonly TabKindId[]
  foldedGroups: Readonly<Record<string, boolean>>
  canEdit: boolean
  open(desc: TabDescriptor): void
  queryClient: QueryClient
  activeKey: string | undefined
  source: LinkSource | null
  /** Attention labels of the flagged sections, by tab key. */
  unseen: Readonly<Record<string, readonly string[]>>
}

export interface ExplorerRowModel {
  key: string
  desc: TabDescriptor
  ref: LinkRef
  label: string
  icon: ReactNode
  note?: string
  title?: string
  trailing?: ReactNode
  pinned: boolean
  attention: boolean
  /** Attention labels of this row's tab, one per flagged section. */
  unseen: readonly string[]
  active: boolean
  link: RowLink
  menu: RowMenuItem[]
}

export interface ExplorerGroupModel {
  /** `kind:id`, the key in the fold map. */
  key: string
  id: string
  label: string
  foldable: boolean
  folded: boolean
  /** What `folded` is while the fold map has no entry, the base for a toggle. */
  defaultFolded: boolean
  note?: string
  title?: string
  icon?: ReactNode
  menu: RowMenuItem[]
  attention: boolean
  rows: ExplorerRowModel[]
  /** Minor rows that fold under "N more". */
  more: ExplorerRowModel[]
}

export interface ExplorerSectionModel {
  kind: TabKindId
  label: string
  folded: boolean
  count: number
  badge: { active: number; failed: boolean } | null
  actions: RowMenuItem[]
  body:
    | { state: "empty"; message: string }
    | { state: "loading" }
    | {
        state: "rows"
        pinned: ExplorerRowModel[]
        loose: ExplorerRowModel[]
        groups: ExplorerGroupModel[]
      }
}

interface RawRow {
  kind: TabKind
  status: "active" | "failed" | undefined
  row: Omit<ExplorerRowModel, "pinned" | "attention" | "unseen" | "active" | "link" | "menu">
  links: readonly LinkRef[]
  group: string | undefined
  minor: boolean
  attention: boolean
  menu: RowMenuItem[]
}

const NO_LABELS: readonly string[] = []

export function buildExplorer(input: ExplorerInput): ExplorerSectionModel[] {
  const ctx: ExplorerCtx = {
    projectId: input.projectId,
    canEdit: input.canEdit,
    open: input.open,
    queryClient: input.queryClient,
  }

  const loaded = EXPLORER_KINDS.flatMap((kind) => {
    const list = input.lists.find((l) => l.kind === kind.id)
    if (list?.unavailable) return []
    const explorer = kind.explorer!
    const raw: RawRow[] = (list?.items ?? []).map((item) => {
      const spec = explorer.rowOf(item, input.projectId)
      return {
        kind,
        status: spec.status,
        group: spec.group,
        minor: !!spec.minor,
        attention: !!spec.attention,
        menu: explorer.actions(item, ctx),
        row: {
          key: tabKey(spec.desc),
          desc: spec.desc,
          ref: { kind: kind.id as TabKindId, id: kindOf(spec.desc).key(spec.desc) },
          label: spec.label,
          icon: spec.icon,
          note: spec.note,
          title: spec.title,
          trailing: spec.trailing,
        },
        links: spec.links,
      }
    })
    return [{ kind, list, raw }]
  })

  const index = buildLinkIndex(
    loaded.flatMap(({ raw }) => raw.map((r) => ({ ref: r.row.ref, links: r.links }))),
  )

  return loaded.map(({ kind, list, raw }) => {
    const explorer = kind.explorer!
    const id = kind.id as TabKindId
    const pinIds = input.pins[id] ?? []
    const finish = (r: RawRow, pinned: boolean): ExplorerRowModel => {
      return {
        ...r.row,
        pinned,
        attention: r.attention,
        unseen: input.unseen[r.row.key] ?? NO_LABELS,
        active: r.row.key === input.activeKey,
        link: rowLinkState(input.source, index, r.row.ref),
        // A row that cannot open offers its menu only once it has failed (to delete it).
        menu: r.row.note && r.status !== "failed" ? [] : r.menu,
      }
    }

    const byId = new Map(raw.map((r) => [r.row.ref.id, r]))
    const pinnedRaw = [...new Set(pinIds)].flatMap((pid) => byId.get(pid) ?? [])
    const pinnedSet = new Set(pinnedRaw)
    const unpinned = raw.filter((r) => !pinnedSet.has(r))

    const items = list?.items
    // A kind without `groupsOf` lists no groups, so all its group ids fall to the orphan headings.
    const specs: ExplorerGroupSpec[] | null = explorer.groupsOf
      ? explorer.groupsOf(items ?? [], list?.groupSource, ctx)
      : []
    // A row naming a group no spec lists lands in a trailing plain group.
    const listed = new Set(specs?.map((g) => g.id))
    const orphans = [...new Set(unpinned.flatMap((r) => r.group ?? []))].filter(
      (g) => !listed.has(g),
    )
    const allSpecs = (specs ?? []).concat(
      orphans.map((g) => ({ id: g, label: g, foldable: false, defaultFolded: false })),
    )

    const loose = unpinned.filter((r) => r.group === undefined).map((r) => finish(r, false))
    const groups: ExplorerGroupModel[] = allSpecs.flatMap((g) => {
      const members = unpinned.filter((r) => r.group === g.id)
      if (members.length === 0) return []
      const key = `${id}:${g.id}`
      const flagged = members.some((r) => (input.unseen[r.row.key]?.length ?? 0) > 0)
      const split = g.foldable && members.some((r) => !r.minor)
      return [
        {
          key,
          id: g.id,
          label: g.label,
          foldable: g.foldable,
          folded: g.foldable ? (input.foldedGroups[key] ?? g.defaultFolded) : false,
          defaultFolded: g.defaultFolded,
          note: g.note,
          title: g.title,
          icon: g.icon,
          menu: g.menu ?? [],
          attention: !!g.attention || flagged,
          rows: members.filter((r) => !split || !r.minor).map((r) => finish(r, false)),
          more: members.filter((r) => split && r.minor).map((r) => finish(r, false)),
        },
      ]
    })

    const active = raw.filter((r) => r.status === "active").length
    const failed = raw[0]?.status === "failed"

    return {
      kind: id,
      label: explorer.label,
      folded: input.foldedKinds.includes(id),
      count: raw.length,
      badge: active > 0 || failed ? { active, failed } : null,
      actions: explorer.categoryActions(ctx),
      body:
        items && items.length === 0 && explorer.empty
          ? { state: "empty" as const, message: explorer.empty }
          : specs === null
            ? { state: "loading" as const }
            : {
                state: "rows" as const,
                pinned: pinnedRaw.map((r) => finish(r, true)),
                loose,
                groups,
              },
    }
  })
}
