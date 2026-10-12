/** Pure link index between a project's networks, reports and runs, and the per-row highlight it drives. */

import type { LinkKind } from "@/stores/workspace-layout"

export interface LinkRef {
  kind: LinkKind
  /** A network's id is its record path. */
  id: string
}
/** Adjacent link keys per `${kind}:${id}` key. */
export type LinkIndex = ReadonlyMap<string, ReadonlySet<string>>
export type LinkSourceMode = "hover" | "tab"
export interface LinkSource extends LinkRef {
  mode: LinkSourceMode
}
export type RowLink = "fill" | "fade" | undefined

export const linkKey = (ref: LinkRef): string => `${ref.kind}:${ref.id}`

/** Links are symmetric: run to its networks, report to its networks, and the inverse. */
export function buildLinkIndex(
  networks: { path: string; run_id?: string | null }[],
  reports: { id: string; network_paths: string[] }[],
): LinkIndex {
  const index = new Map<string, Set<string>>()
  const link = (a: LinkRef, b: LinkRef) => {
    for (const [x, y] of [[a, b], [b, a]] as const) {
      const key = linkKey(x)
      const set = index.get(key) ?? new Set<string>()
      set.add(linkKey(y))
      index.set(key, set)
    }
  }
  for (const n of networks) {
    if (n.run_id) link({ kind: "network", id: n.path }, { kind: "run", id: n.run_id })
  }
  for (const r of reports) {
    for (const path of r.network_paths) link({ kind: "report", id: r.id }, { kind: "network", id: path })
  }
  return index
}

/** Per-row state for one source. */
export function rowLinkState(source: LinkSource | null, index: LinkIndex, row: LinkRef): RowLink {
  if (!source) return undefined
  const linked = index.get(linkKey(source))
  const key = linkKey(row)
  if (key === linkKey(source) || linked?.has(key)) return "fill"
  if (source.mode !== "hover" || !linked) return undefined
  const prefix = `${row.kind}:`
  for (const k of linked) if (k.startsWith(prefix)) return "fade"
  return undefined
}
