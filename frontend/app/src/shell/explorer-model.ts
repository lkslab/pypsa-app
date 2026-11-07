/** The explorer's tree as plain data: lists, pins, folds and links in, sections of rows out. */
import type { QueryClient } from "@tanstack/react-query"
import type { ReactNode } from "react"
import {
  KINDS,
  kindOf,
  tabKey,
  type ExplorerCtx,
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
}

export interface ExplorerInput {
  projectId: string
  lists: readonly KindList[]
  pins: Partial<Record<TabKindId, readonly string[]>>
  foldedKinds: readonly TabKindId[]
  canEdit: boolean
  open(desc: TabDescriptor): void
  queryClient: QueryClient
  activeKey: string | undefined
  source: LinkSource | null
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
  /** Group name above the first unpinned row of that group. */
  heading?: string
  active: boolean
  link: RowLink
  menu: RowMenuItem[]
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
    | { state: "rows"; pinned: ExplorerRowModel[]; rows: ExplorerRowModel[] }
}

interface RawRow {
  kind: TabKind
  status: "active" | "failed" | undefined
  row: Omit<ExplorerRowModel, "pinned" | "heading" | "active" | "link" | "menu">
  links: readonly LinkRef[]
  group: string | undefined
  menu: RowMenuItem[]
}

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
    const finish = (r: RawRow, pinned: boolean, heading?: string): ExplorerRowModel => {
      return {
        ...r.row,
        pinned,
        heading,
        active: r.row.key === input.activeKey,
        link: rowLinkState(input.source, index, r.row.ref),
        // A row that cannot open offers its menu only once it has failed (to delete it).
        menu: r.row.note && r.status !== "failed" ? [] : r.menu,
      }
    }

    const byId = new Map(raw.map((r) => [r.row.ref.id, r]))
    const pinnedRaw = [...new Set(pinIds)].flatMap((pid) => byId.get(pid) ?? [])
    const pinnedSet = new Set(pinnedRaw)
    const seen = new Set<string>()
    const rows = raw
      .filter((r) => !pinnedSet.has(r))
      .map((r) => {
        const heading = r.group !== undefined && !seen.has(r.group) ? r.group : undefined
        if (r.group !== undefined) seen.add(r.group)
        return finish(r, false, heading)
      })

    const active = raw.filter((r) => r.status === "active").length
    const failed = raw[0]?.status === "failed"
    const items = list?.items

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
          : { state: "rows" as const, pinned: pinnedRaw.map((r) => finish(r, true)), rows },
    }
  })
}
