import { matchPath } from "react-router"
import { allFields, fieldOf, KINDS, kindOf, type FieldName, type TabDescriptor } from "./kinds"
import type { TabKind } from "./types"

export type FieldPatch = Partial<Record<FieldName, string | null>>

export interface ResolvedTab {
  /** The descriptor carries the project the location addresses, which need not be the active one. */
  desc: TabDescriptor
  /** Every declared field of the kind, `null` when the URL does not carry it. */
  fields: FieldPatch
}

export const tabKey = (desc: TabDescriptor): string => `${desc.kind}:${kindOf(desc).key(desc)}`

/**
 * The canonical stored form: undefined for null, empty, a value the codec
 * rejects, or one whose formatted form equals the default's.
 */
export function normalizeField(
  kind: TabKind,
  name: FieldName,
  value: string | null | undefined,
): string | undefined {
  if (!value) return undefined
  const def = fieldOf(kind, name)
  if (!def) return value
  const parsed = def.codec.parse(value)
  if (parsed === null) return undefined
  const formatted = def.codec.format(parsed)
  return formatted === def.codec.format(def.default) ? undefined : formatted
}

/** The kind's push-history field names. */
export function pushFields(kind: TabKind): readonly FieldName[] {
  return allFields(kind)
    .filter((f) => f.history === "push")
    .map((f) => f.name as FieldName)
}

/** Serialize a tab into its URL: declared fields in order, none empty or at default. */
export function tabHref(desc: TabDescriptor, fields: Readonly<FieldPatch> = {}): string {
  const kind = kindOf(desc)
  const params = new URLSearchParams()
  for (const f of allFields(kind)) {
    const value = normalizeField(kind, f.name as FieldName, fields[f.name as FieldName])
    if (value !== undefined) params.set(f.name, value)
  }
  const query = params.toString()
  const address = `/projects/${desc.projectId}/${kind.segment}/${kind.encodeId(desc)}`
  return query ? `${address}?${query}` : address
}

/** Resolve a location to the tab it addresses, or null for a route no tab speaks for. */
export function resolveTab(pathname: string, search = ""): ResolvedTab | null {
  const match = matchPath("/projects/:projectId/:segment/*", pathname)
  const { projectId, segment } = match?.params ?? {}
  if (!projectId || !segment) return null
  const kind = Object.values(KINDS).find((k) => k.segment === segment) as TabKind | undefined
  if (!kind) return null
  const desc = kind.decodeId(match?.params["*"] ?? "", projectId)
  if (!desc) return null
  const q = new URLSearchParams(search)
  const fields: FieldPatch = {}
  for (const f of allFields(kind)) fields[f.name as FieldName] = q.get(f.name)
  return { desc: desc as TabDescriptor, fields }
}

export type LocationResolution =
  | { status: "root" }
  | { status: "tab"; tab: ResolvedTab }
  | { status: "unknown" }

/** Classify a location inside a project: its root, a tab, or a route no tab speaks for. */
export function resolveLocation(
  pathname: string,
  search: string,
  projectId: string,
): LocationResolution {
  if (matchPath({ path: `/projects/${projectId}`, end: true }, pathname)) return { status: "root" }
  const tab = resolveTab(pathname, search)
  return tab ? { status: "tab", tab } : { status: "unknown" }
}
