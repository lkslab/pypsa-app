import { isRecord } from "@/lib/persisted"
import { normalizeField, tabKey } from "./codec"
import { parseFrame, type FrameState } from "./frame"
import {
  KINDS,
  allFields,
  kindOf,
  type FieldName,
  type ScratchSection,
  type TabDescriptor,
} from "./kinds"
import type { ProjectTabs, TabGroup } from "./store"
import type { TabEntry } from "./types"

const MAX_GROUPS = 2

/** The empty workspace. Networks are opened from the pages or the palette. */
export const emptyTabs = (): ProjectTabs => ({
  groups: [{ id: "g1", entries: [], activeKey: null }],
  focusedGroupId: "g1",
})

/** Declared fields only, string values through `normalizeField`, so defaults and empties fall out. */
function parseFields(desc: TabDescriptor, raw: unknown): TabEntry["state"]["fields"] {
  const kind = kindOf(desc)
  const fields: TabEntry["state"]["fields"] = {}
  if (!isRecord(raw)) return fields
  for (const { name } of allFields(kind)) {
    const value = raw[name]
    if (typeof value !== "string") continue
    const stored = normalizeField(kind, name as FieldName, value)
    if (stored !== undefined) fields[name as FieldName] = stored
  }
  return fields
}

function parseScratch(desc: TabDescriptor, raw: unknown): TabEntry["state"]["scratch"] {
  const scratch: TabEntry["state"]["scratch"] = {}
  if (!isRecord(raw)) return scratch
  for (const { id, scratch: def } of kindOf(desc).sections) {
    if (!def || !Object.hasOwn(raw, id)) continue
    const parsed = def.parse(raw[id])
    if (parsed !== null) scratch[id as ScratchSection] = parsed
  }
  return scratch
}

function parseEntry(raw: unknown, projectId: string): TabEntry | null {
  if (!isRecord(raw) || !isRecord(raw.desc)) return null
  const kind = raw.desc.kind
  if (typeof kind !== "string" || !Object.hasOwn(KINDS, kind)) return null
  if (!kindOf(raw.desc as TabDescriptor).isDescriptor(raw.desc)) return null
  const desc = raw.desc as TabDescriptor
  if (desc.projectId !== projectId) return null
  const state = isRecord(raw.state) ? raw.state : {}
  return {
    key: tabKey(desc),
    desc,
    state: {
      fields: parseFields(desc, state.fields),
      scratch: parseScratch(desc, state.scratch),
    },
  }
}

function parseGroup(raw: Record<string, unknown> & { id: string }, projectId: string): TabGroup {
  const keys = new Set<string>()
  const entries = (Array.isArray(raw.entries) ? raw.entries : [])
    .map((e) => parseEntry(e, projectId))
    .filter((e): e is TabEntry => e !== null && !keys.has(e.key) && keys.add(e.key) !== undefined)
  const activeKey = entries.some((e) => e.key === raw.activeKey)
    ? (raw.activeKey as string)
    : (entries[0]?.key ?? null)
  return { id: raw.id, entries, activeKey }
}

/**
 * Rebuild one project's stored workspace into the current shape. Anything a
 * build no longer understands, and any entry owned by another project, is
 * dropped and the group invariants restored: at most two groups, valid active
 * and focused ids, emptied groups gone unless one sole empty group remains.
 */
export function parseProjectTabs(raw: unknown, projectId: string): ProjectTabs {
  const p = isRecord(raw) ? raw : {}
  const ids = new Set<string>()
  const parsed = (Array.isArray(p.groups) ? p.groups : [])
    .filter(
      (g): g is Record<string, unknown> & { id: string } => isRecord(g) && typeof g.id === "string",
    )
    .filter((g) => !ids.has(g.id) && ids.add(g.id) !== undefined)
    .slice(0, MAX_GROUPS)
    .map((g) => parseGroup(g, projectId))
  const nonEmpty = parsed.filter((g) => g.entries.length > 0)
  const groups = nonEmpty.length > 0 ? nonEmpty : parsed.slice(0, 1)
  if (groups.length === 0) return emptyTabs()
  const focusedGroupId = groups.some((g) => g.id === p.focusedGroupId)
    ? (p.focusedGroupId as string)
    : groups[0].id
  return { groups, focusedGroupId }
}

/** The stored map of projects, slice by slice. The active project is never restored: UrlSync names it from the route. */
export function parseWorkspace(raw: unknown): {
  projects: Record<string, ProjectTabs>
  frame: Pick<FrameState, "chat" | "sizes">
} {
  const source = isRecord(raw) && isRecord(raw.projects) ? raw.projects : {}
  const projects: Record<string, ProjectTabs> = {}
  for (const [id, slice] of Object.entries(source)) projects[id] = parseProjectTabs(slice, id)
  return { projects, frame: parseFrame(isRecord(raw) ? raw.frame : undefined) }
}
