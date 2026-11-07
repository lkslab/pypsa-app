/** Pure link index between a project's networks, reports and runs, and the per-row highlight it drives. */

import type { LinkRef } from "@/workspace"

/** Adjacent link keys per `${kind}:${id}` key. */
export type LinkIndex = ReadonlyMap<string, ReadonlySet<string>>
export type LinkSourceMode = "hover" | "tab"
export interface LinkSource extends LinkRef {
  mode: LinkSourceMode
}
export type RowLink = "fill" | "fade" | undefined

export const linkKey = (ref: LinkRef): string => `${ref.kind}:${ref.id}`

/** Links are symmetric: each entry's links point back at it. */
export function buildLinkIndex(
  entries: readonly { ref: LinkRef; links: readonly LinkRef[] }[],
): LinkIndex {
  const index = new Map<string, Set<string>>()
  const add = (a: LinkRef, b: LinkRef) => {
    const key = linkKey(a)
    const set = index.get(key) ?? new Set<string>()
    set.add(linkKey(b))
    index.set(key, set)
  }
  for (const { ref, links } of entries) {
    for (const other of links) {
      add(ref, other)
      add(other, ref)
    }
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
