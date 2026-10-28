/**
 * Workspace editor tabs, arranged in one or two groups (VS Code editor groups)
 * per project. Every project keeps its own groups, and exactly one project is
 * active at a time — the one whose workspace is on screen.
 *
 * The store is the source of truth for a project's workspace only. The URL is
 * a projection of the focused group's active tab, maintained by UrlSync — the
 * only code that touches the router for tabs, mounted inside the project
 * workspace route. Components never navigate to switch or mutate tabs; they
 * call store actions and the URL follows. Content components read their own tab
 * through the tab context (stores/tab-context.tsx), never "the active tab".
 * Everything outside the workspace (lists, settings, admin) is ordinary
 * routing.
 */
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { matchPath } from "react-router"
import { encodeUrlPath } from "@/lib/url-path"
import { useMobileView } from "./mobile-view"

/**
 * The artifacts the workspace can hold as tabs. A file tab is a read-only view
 * of one workdir file, or, with `sessionId`, of one assistant session artifact
 * (`specs.yaml`, `bundle.yaml`), which lives outside the listed workdir.
 */
export type TabDescriptor =
  /** `path` is the project-relative record path, the network's whole identity. */
  | { kind: "network"; path: string }
  | { kind: "report"; reportId: string }
  | { kind: "file"; path: string; sessionId?: string }
  /** The files one assistant session read and wrote. One tab per session. */
  | { kind: "context"; sessionId: string }
  /** The figure ranker's decisions in one assistant session, plotted. */
  | { kind: "ranking"; sessionId: string }
  /**
   * One document an assistant session read beyond its files (a knowledge base
   * card, a policy registry answer, its instructions), by the document path
   * the session's Context tab lists; `query` is the URL query of a narrowed
   * policy table, canonical (URLSearchParams) so equal queries share a tab.
   */
  | { kind: "knowledge"; sessionId: string; path: string; query?: string }
  | { kind: "run"; runId: string }
  /**
   * A study session's run before it is submitted (lkslab/pypsa-app#496): its
   * Inputs board, by the planning session's id.
   */
  | { kind: "planned"; sessionId: string }

/** Per-tab state keys that mirror the URL, as opposed to the store-only rest. */
export type AddressableField =
  | "component"
  | "row"
  | "carrier"
  | "size"
  | "buscolor"
  | "width"
  | "branchcolor"
  | "buscmap"
  | "branchcmap"
  | "flow"
  | "pie"
  | "split"
  | "scale"
  | "t"
  | "section"
  | "job"

export interface TabEntry {
  key: string
  desc: TabDescriptor
  /** Per-tab state. Addressable slots mirror the URL; the rest is store-only. */
  state: Record<string, unknown>
}

/**
 * An editor group: one tab strip plus the content of its active tab. The same
 * artifact may be open in several groups (each with its own state), but at most
 * once per group — entry identity is (groupId, key).
 */
export interface TabGroup {
  id: string
  entries: TabEntry[]
  /** null while an unresolvable URL shows, or while a sole group sits empty. */
  activeKey: string | null
}

/** One project's workspace. Invariants hold per project, not globally. */
export interface ProjectTabs {
  /** Editor groups, left to right. At least one, and only a sole group may be empty (see prune). */
  groups: TabGroup[]
  focusedGroupId: string
}

export const tabKey = (d: TabDescriptor): string => {
  if (d.kind === "network") return `network:${d.path}`
  if (d.kind === "report") return `report:${d.reportId}`
  if (d.kind === "run") return `run:${d.runId}`
  if (d.kind === "planned") return `planned:${d.sessionId}`
  if (d.kind === "file") return `file:${d.sessionId ?? ""}:${d.path}`
  if (d.kind === "context") return `context:${d.sessionId}`
  if (d.kind === "ranking") return `ranking:${d.sessionId}`
  return `knowledge:${d.sessionId}:${d.path}${d.query ? `?${d.query}` : ""}`
}

/**
 * Addressable fields whose change is a history entry (like switching a page),
 * as opposed to a refinement of the current one (like selecting a row).
 */
const PUSH_FIELDS: Record<TabDescriptor["kind"], AddressableField[]> = {
  network: [
    "carrier",
    "size",
    "buscolor",
    "width",
    "branchcolor",
    "buscmap",
    "branchcmap",
    "flow",
    "pie",
    "split",
    "scale",
  ],
  report: [],
  file: [],
  context: [],
  ranking: [],
  knowledge: [],
  run: [],
  planned: [],
}

/** Derived, so a new kind missed here cannot silently drop its persisted tabs. */
const KINDS = new Set(Object.keys(PUSH_FIELDS))
const isEntry = (e: unknown): e is TabEntry =>
  !!e &&
  typeof e === "object" &&
  typeof (e as TabEntry).key === "string" &&
  KINDS.has((e as TabEntry).desc?.kind) &&
  ((e as TabEntry).desc.kind !== "network" || typeof (e as { desc: { path?: unknown } }).desc.path === "string")

const str = (v: unknown) => (typeof v === "string" && v ? v : null)

/** `decodeURIComponent`, falling back to the raw value on a malformed escape
 * (a stray `%` in a filename, e.g. `50%.md`), the same fallback convention
 * react-router's own path decoding uses. `resolveTab` runs inside `UrlSync`,
 * which renders above the app's only `ErrorBoundary`, so a throw here would
 * white-screen the whole shell instead of just showing the wrong-looking path. */
function safeDecodeURIComponent(value: string): string {
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}

/**
 * A persisted entry may still carry the old "view" slot a network used before
 * it was renamed to "section". Rename it in place on a network that has not
 * already got a section, and drop it everywhere else, the field itself is
 * gone from this build.
 */
function migrateViewField(e: TabEntry): TabEntry {
  const { view, ...rest } = e.state
  if (!("view" in e.state)) return e
  const section = e.desc.kind === "network" && !("section" in rest) && str(view) ? str(view) : undefined
  return { ...e, state: section ? { ...rest, section } : rest }
}

/** Serialize a tab's stored addressable state back into a URL. Inverse of resolveTab. */
export function tabPath(projectId: string, entry: TabEntry): string {
  const { desc, state } = entry
  const base = `/projects/${projectId}`
  if (desc.kind === "context") return `${base}/context/${encodeURIComponent(desc.sessionId)}`
  if (desc.kind === "ranking") return `${base}/ranking/${encodeURIComponent(desc.sessionId)}`
  if (desc.kind === "knowledge") {
    const path = `${base}/knowledge/${encodeURIComponent(desc.sessionId)}/${encodeUrlPath(desc.path)}`
    return desc.query ? `${path}?${desc.query}` : path
  }
  if (desc.kind === "file") {
    const path = `${base}/files/${encodeUrlPath(desc.path)}`
    return desc.sessionId ? `${path}?session=${encodeURIComponent(desc.sessionId)}` : path
  }
  if (desc.kind === "report") return `${base}/reports/${desc.reportId}`
  if (desc.kind === "planned") return `${base}/planned/${encodeURIComponent(desc.sessionId)}`
  const params = new URLSearchParams()
  if (desc.kind === "run") {
    const section = str(state.section)
    const job = str(state.job)
    if (section) params.set("section", section)
    if (job) params.set("job", job)
    const query = params.toString()
    return query ? `${base}/runs/${desc.runId}?${query}` : `${base}/runs/${desc.runId}`
  }
  const component = str(state.component)
  const row = str(state.row)
  const section = str(state.section)
  const carrier = str(state.carrier)
  const size = str(state.size)
  const buscolor = str(state.buscolor)
  const width = str(state.width)
  const branchcolor = str(state.branchcolor)
  const buscmap = str(state.buscmap)
  const branchcmap = str(state.branchcmap)
  const flow = str(state.flow)
  const pie = str(state.pie)
  const split = str(state.split)
  const scale = str(state.scale)
  const t = str(state.t)
  if (component) params.set("component", component)
  if (row) params.set("row", row)
  if (section && section !== "map") params.set("section", section)
  if (carrier) params.set("carrier", carrier)
  if (size) params.set("size", size)
  if (buscolor) params.set("buscolor", buscolor)
  if (width) params.set("width", width)
  if (branchcolor) params.set("branchcolor", branchcolor)
  if (buscmap) params.set("buscmap", buscmap)
  if (branchcmap) params.set("branchcmap", branchcmap)
  if (flow) params.set("flow", flow)
  if (pie === "0") params.set("pie", "0")
  if (split === "1") params.set("split", "1")
  if (scale && scale !== "1") params.set("scale", scale)
  if (t) params.set("t", t)
  const query = params.toString()
  const address = `${base}/networks/${encodeUrlPath(desc.path)}`
  return query ? `${address}?${query}` : address
}

export interface ResolvedTab {
  /** The project the location addresses, which need not be the active one. */
  projectId: string
  desc: TabDescriptor
  /** URL-carried state merged into the tab entry on every sync. */
  addressable: Partial<Record<AddressableField, string | null>>
}

/** Percent-decoding that leaves a malformed escape as typed rather than throwing on a hand-edited URL. */
function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}

/** Resolve a location to the tab it addresses, or null for a route no tab speaks for. */
export function resolveTab(pathname: string, search = ""): ResolvedTab | null {
  const q = new URLSearchParams(search)

  const context = matchPath("/projects/:projectId/context/:sessionId", pathname)
  if (context?.params.projectId && context.params.sessionId) {
    return {
      projectId: context.params.projectId,
      desc: { kind: "context", sessionId: decodeURIComponent(context.params.sessionId) },
      addressable: {},
    }
  }
  const ranking = matchPath("/projects/:projectId/ranking/:sessionId", pathname)
  if (ranking?.params.projectId && ranking.params.sessionId) {
    return {
      projectId: ranking.params.projectId,
      desc: { kind: "ranking", sessionId: decodeURIComponent(ranking.params.sessionId) },
      addressable: {},
    }
  }
  const knowledge = matchPath("/projects/:projectId/knowledge/:sessionId/*", pathname)
  if (knowledge?.params.projectId && knowledge.params.sessionId && knowledge.params["*"]) {
    const query = q.toString()
    return {
      projectId: knowledge.params.projectId,
      desc: {
        kind: "knowledge",
        sessionId: decodeURIComponent(knowledge.params.sessionId),
        path: decodeURIComponent(knowledge.params["*"]),
        ...(query ? { query } : {}),
      },
      addressable: {},
    }
  }
  // A splat, not a single `:id` segment, a project file's path is its own
  // identity and may be nested (react-router does not decode it for us, so
  // this is the one place that undoes `encodeUrlPath`).
  const file = matchPath("/projects/:projectId/files/*", pathname)
  if (file?.params.projectId && file.params["*"]) {
    const session = q.get("session")
    return {
      projectId: file.params.projectId,
      desc: {
        kind: "file",
        path: safeDecodeURIComponent(file.params["*"]),
        ...(session ? { sessionId: session } : {}),
      },
      addressable: {},
    }
  }
  const report = matchPath("/projects/:projectId/reports/:id", pathname)
  if (report?.params.projectId && report.params.id) {
    return {
      projectId: report.params.projectId,
      desc: { kind: "report", reportId: report.params.id },
      addressable: {},
    }
  }
  const network = matchPath("/projects/:projectId/networks/*", pathname)
  if (network?.params.projectId && network.params["*"]) {
    return {
      projectId: network.params.projectId,
      desc: { kind: "network", path: safeDecode(network.params["*"]) },
      addressable: {
        component: q.get("component"),
        row: q.get("row"),
        section: q.get("section") ?? q.get("view"),
        carrier: q.get("carrier"),
        size: q.get("size"),
        buscolor: q.get("buscolor"),
        width: q.get("width"),
        branchcolor: q.get("branchcolor"),
        buscmap: q.get("buscmap"),
        branchcmap: q.get("branchcmap"),
        flow: q.get("flow"),
        pie: q.get("pie"),
        split: q.get("split"),
        scale: q.get("scale"),
        t: q.get("t"),
      },
    }
  }
  const planned = matchPath("/projects/:projectId/planned/:sessionId", pathname)
  if (planned?.params.projectId && planned.params.sessionId) {
    return {
      projectId: planned.params.projectId,
      desc: { kind: "planned", sessionId: safeDecode(planned.params.sessionId) },
      addressable: {},
    }
  }
  const run = matchPath("/projects/:projectId/runs/:id", pathname)
  if (run?.params.projectId && run.params.id) {
    return {
      projectId: run.params.projectId,
      desc: { kind: "run", runId: run.params.id },
      addressable: { section: q.get("section"), job: q.get("job") },
    }
  }
  return null
}

export interface OpenOptions {
  groupId?: string
  background?: boolean
  state?: TabEntry["state"]
}

interface TabStore {
  /** Per project id, that project's editor groups. */
  projects: Record<string, ProjectTabs>
  /** The project whose workspace is mounted. Every action below is a no-op while null. */
  activeProjectId: string | null
  /** Switch the workspace to a project, minting an empty one on first visit. */
  setActiveProject: (projectId: string | null) => void
  /**
   * Focus an existing tab in the target group (focused by default) or create one
   * there — even if the artifact is already open in the other group; that is how
   * a duplicate is made deliberately (VS Code semantics). A `background` open
   * (a board gained a figure while the reader is elsewhere) appends behind the
   * group's active tab, leaves an open tab where it is, and never brings the
   * mobile editor forward; in an empty group it opens as usual, the tab that
   * splits the frame. `state` seeds a newly created tab (its section, say).
   */
  open: (desc: TabDescriptor, opts?: OpenOptions) => void
  /**
   * Close a tab. The neighbor becomes active, an emptied non-sole group is
   * removed, and an emptied sole group stays as the empty workspace.
   */
  close: (groupId: string, key: string) => void
  /** Close every other tab in the group; the kept tab becomes active. */
  closeOthers: (groupId: string, key: string) => void
  /**
   * Close an artifact's tabs in every group of every project — for entities that
   * no longer exist. Deletes are fired from the global lists, where no project is
   * active, so this one deliberately ignores the active project.
   */
  closeEverywhere: (desc: TabDescriptor) => void
  /** Close one project's tab, whichever project is active. For a tab the project no longer holds. */
  closeTabInProject: (projectId: string, key: string) => void
  /** Forget a project's workspace, for a project that is gone. */
  removeProject: (projectId: string) => void
  /** Activate a tab; also focuses its group. */
  activate: (groupId: string, key: string) => void
  /** Deactivate a group's tabs (focused by default) while an unresolvable URL shows. */
  deactivate: (groupId?: string) => void
  focusGroup: (groupId: string) => void
  /**
   * Move a tab. dst.index is the insertion index after the tab has been removed
   * from its source. Same-group reorder today; the signature is ready for
   * cross-group drops.
   */
  moveTab: (src: { groupId: string; key: string }, dst: { groupId: string; index: number }) => void
  /** Clone a tab (state copy) into the other group, creating it if needed. Max two groups. */
  splitRight: (groupId: string, key: string) => void
  moveToOtherGroup: (groupId: string, key: string) => void
  /** Patch a tab's state. */
  setTabState: (groupId: string, key: string, patch: Record<string, unknown>) => void
  /**
   * The only url -> store path. Idempotent, never navigates. Resolution order:
   * focused group, then the other group (focus follows — back/forward reveals
   * rather than duplicates), then create in the focused group.
   */
  syncFromLocation: (resolved: ResolvedTab) => void
}

/** What the selectors below need: the projects and which one is active. */
type TabsRoot = Pick<TabStore, "projects" | "activeProjectId">

/** Stable empties, so selectors reading an absent project keep their identity. */
const NO_GROUPS: TabGroup[] = []
const NO_GROUP: TabGroup = { id: "g1", entries: [], activeKey: null }

/** The active project's workspace, or undefined when no project is active. */
export const activeSlice = (s: TabsRoot): ProjectTabs | undefined =>
  s.activeProjectId ? s.projects[s.activeProjectId] : undefined

export const groupsOf = (s: TabsRoot): TabGroup[] => activeSlice(s)?.groups ?? NO_GROUPS

/** True when there is nothing open to show in the editor, no project or every group empty. */
export const isEditorEmpty = (s: TabsRoot): boolean => groupsOf(s).every((g) => g.entries.length === 0)

export const focusedGroupIdOf = (s: TabsRoot): string => activeSlice(s)?.focusedGroupId ?? NO_GROUP.id

/** The focused group within a slice. Internal, for the reducers below. */
const focusedIn = (slice: ProjectTabs): TabGroup =>
  slice.groups.find((g) => g.id === slice.focusedGroupId) ?? slice.groups[0]

export const focusedGroup = (s: TabsRoot): TabGroup => {
  const slice = activeSlice(s)
  return slice ? focusedIn(slice) : NO_GROUP
}

export const activeEntry = (g: TabGroup): TabEntry | undefined => g.entries.find((e) => e.key === g.activeKey)

/**
 * The URL the current state projects to, taken from the focused group's active
 * tab. The project root when there is none (the empty or deactivated
 * workspace) and "/" while no project is active.
 */
export function projectLocation(s: TabsRoot): string {
  const slice = activeSlice(s)
  if (!slice || !s.activeProjectId) return "/"
  const entry = activeEntry(focusedIn(slice))
  return entry ? tabPath(s.activeProjectId, entry) : `/projects/${s.activeProjectId}`
}

/** Identity of the projected location for history purposes: change = push, same = replace. */
export function historyKey(s: TabsRoot): string {
  const g = focusedGroup(s)
  const entry = activeEntry(g)
  const project = s.activeProjectId ?? ""
  if (!entry) return `${project}:${g.id}:none`
  const fields = PUSH_FIELDS[entry.desc.kind].map((f) => str(entry.state[f]) ?? "")
  return [project, g.id, entry.key, ...fields].join("\u0000")
}

const newGroup = (id: string, entries: TabEntry[] = [], activeKey: string | null = null): TabGroup => ({
  id,
  entries,
  activeKey,
})

const nextGroupId = (groups: TabGroup[]): string =>
  `g${Math.max(0, ...groups.map((g) => Number.parseInt(g.id.slice(1), 10) || 0)) + 1}`

const withGroup = (groups: TabGroup[], id: string, patch: Partial<TabGroup>): TabGroup[] =>
  groups.map((g) => (g.id === id ? { ...g, ...patch } : g))

/** Remove a tab from a group, promoting the index-preserving neighbor if it was active. */
function closeInGroup(g: TabGroup, key: string): TabGroup {
  const i = g.entries.findIndex((e) => e.key === key)
  if (i === -1) return g
  const entries = g.entries.filter((_, j) => j !== i)
  const activeKey = g.activeKey === key ? ((entries[i] ?? entries[entries.length - 1])?.key ?? null) : g.activeKey
  return { ...g, entries, activeKey }
}

/**
 * Enforce the group invariants. Drop emptied groups, but keep one — only a sole
 * group may be empty (the empty workspace). Keep focus valid.
 */
function prune(s: ProjectTabs): ProjectTabs {
  let groups = s.groups.filter((g) => g.entries.length > 0)
  if (groups.length === 0) {
    // s.groups is never empty — emptySlice and the persist merge both guarantee
    // it — so focusedIn always resolves here. Only the filtered list can empty.
    groups = [newGroup(focusedIn(s).id)]
  }
  const focusedGroupId = groups.some((g) => g.id === s.focusedGroupId) ? s.focusedGroupId : groups[0].id
  return { groups, focusedGroupId }
}

const afterActiveIndex = (g: TabGroup): number => {
  const i = g.entries.findIndex((e) => e.key === g.activeKey)
  return i === -1 ? g.entries.length : i + 1
}

/**
 * Land an entry in another group at `at` and follow it with the focus, leaving
 * `source` in place of the group it came from (already closed or left intact by
 * the caller). The artifact may already sit in the destination — then it is
 * activated and the arriving copy dropped.
 */
function landInGroup(s: ProjectTabs, source: TabGroup, dest: TabGroup, entry: TabEntry, at: number): ProjectTabs {
  const entries = dest.entries.some((e) => e.key === entry.key)
    ? dest.entries
    : [...dest.entries.slice(0, at), entry, ...dest.entries.slice(at)]
  const groups = s.groups.map((g) =>
    g.id === source.id ? source : g.id === dest.id ? { ...g, entries, activeKey: entry.key } : g,
  )
  return prune({ groups, focusedGroupId: dest.id })
}

/**
 * Send a tab to the other group, splitting one off if there isn't one yet. `copy`
 * leaves the tab in place with a cloned state (split right); otherwise it moves.
 */
function sendToOtherGroup(s: ProjectTabs, groupId: string, key: string, copy: boolean): ProjectTabs {
  const from = s.groups.find((g) => g.id === groupId)
  const entry = from?.entries.find((e) => e.key === key)
  if (!from || !entry) return s
  const sent: TabEntry = copy ? { key, desc: entry.desc, state: structuredClone(entry.state) } : entry
  const source = copy ? from : closeInGroup(from, key)

  const other = s.groups.find((g) => g.id !== groupId)
  if (!other) {
    const id = nextGroupId(s.groups)
    return prune({
      groups: [...withGroup(s.groups, from.id, source), newGroup(id, [sent], key)],
      focusedGroupId: id,
    })
  }
  return landInGroup(s, source, other, sent, afterActiveIndex(other))
}

/** Strip every entry of `kind` from a persisted payload, whatever shape the rest has. */
function dropEntriesOfKind(persisted: unknown, kind: TabDescriptor["kind"]): unknown {
  const p = (persisted ?? {}) as { projects?: unknown }
  if (!p.projects || typeof p.projects !== "object") return persisted
  const projects: Record<string, unknown> = {}
  for (const [id, slice] of Object.entries(p.projects as Record<string, unknown>)) {
    const groups = (slice as { groups?: unknown } | null)?.groups
    projects[id] = Array.isArray(groups)
      ? {
          ...(slice as object),
          groups: groups.map((g) =>
            g && typeof g === "object" && Array.isArray((g as TabGroup).entries)
              ? { ...g, entries: (g as TabGroup).entries.filter((e) => e?.desc?.kind !== kind) }
              : g,
          ),
        }
      : slice
  }
  return { ...p, projects }
}

/**
 * Rebuild a persisted project slice into something this build understands. A
 * malformed entry would crash tabPath or the icon lookup, so anything
 * unrecognized is dropped or repaired and the group invariants are
 * re-established. Entries of kinds that left the workspace fall out here too.
 */
export function mergePersistedGroups(persisted: unknown): ProjectTabs {
  const p = (persisted ?? {}) as { groups?: unknown; focusedGroupId?: unknown }
  const seen = new Set<string>()
  let groups: TabGroup[] = (Array.isArray(p.groups) ? p.groups : [])
    .filter((g): g is TabGroup => !!g && typeof g === "object" && typeof (g as TabGroup).id === "string")
    .filter((g) => !seen.has(g.id) && seen.add(g.id))
    .slice(0, 2)
    .map((g) => {
      const keys = new Set<string>()
      const entries = (Array.isArray(g.entries) ? g.entries : [])
        .filter(isEntry)
        .filter((e) => !keys.has(e.key) && keys.add(e.key))
        // Per-tab state is rebuildable, so a missing one is repaired rather than
        // dropped — tabPath reads it unguarded and would crash the boot.
        .map((e) => (e.state && typeof e.state === "object" ? e : { ...e, state: {} }))
        .map(migrateViewField)
      const activeKey = entries.some((e) => e.key === g.activeKey) ? g.activeKey : (entries[0]?.key ?? null)
      return { id: g.id, entries, activeKey }
    })
  // Drop emptied groups, but a persisted sole empty group is a valid empty
  // workspace. Only junk with no groups at all falls back to the default.
  const nonEmpty = groups.filter((g) => g.entries.length > 0)
  groups = nonEmpty.length > 0 ? nonEmpty : groups.slice(0, 1)
  if (groups.length === 0) groups = emptySlice().groups
  const focusedGroupId = groups.some((g) => g.id === p.focusedGroupId) ? (p.focusedGroupId as string) : groups[0].id
  return { groups, focusedGroupId }
}

/**
 * Repair the persisted map of projects, slice by slice. The active project is
 * not restored: UrlSync names it from the route, and a stale one would let tabs
 * land in a workspace nobody is looking at.
 */
function mergePersistedProjects(persisted: unknown): TabsRoot {
  const p = (persisted ?? {}) as { projects?: unknown }
  const source = p.projects && typeof p.projects === "object" ? (p.projects as Record<string, unknown>) : {}
  const projects: Record<string, ProjectTabs> = {}
  for (const [id, slice] of Object.entries(source)) projects[id] = mergePersistedGroups(slice)
  return { projects, activeProjectId: null }
}

/** The empty workspace. Networks are opened from the pages or the palette. */
const emptySlice = (): ProjectTabs => ({ groups: [newGroup("g1")], focusedGroupId: "g1" })

/**
 * Run a reducer over the active project's slice. Every tab action goes through
 * here, which is what makes them all no-ops while no project is active.
 */
const onActive =
  (fn: (slice: ProjectTabs) => ProjectTabs) =>
  (s: TabStore): Partial<TabStore> | TabStore => {
    const id = s.activeProjectId
    if (!id) return s
    const slice = s.projects[id] ?? emptySlice()
    const next = fn(slice)
    if (next === slice) return s
    return { projects: { ...s.projects, [id]: next } }
  }

/** Run a reducer over one named project's slice, active or not. */
const oneSlice =
  (projectId: string, fn: (slice: ProjectTabs) => ProjectTabs) =>
  (s: TabStore): Partial<TabStore> | TabStore => {
    const slice = s.projects[projectId]
    if (!slice) return s
    const next = fn(slice)
    return next === slice ? s : { projects: { ...s.projects, [projectId]: next } }
  }

/**
 * Run a reducer over every project's slice. A deleted artifact is gone from all
 * of them, and the delete comes from a list page where none is active.
 */
const everySlice =
  (fn: (slice: ProjectTabs) => ProjectTabs) =>
  (s: TabStore): Partial<TabStore> | TabStore => {
    let changed = false
    const projects: Record<string, ProjectTabs> = {}
    for (const [id, slice] of Object.entries(s.projects)) {
      const next = fn(slice)
      changed ||= next !== slice
      projects[id] = next
    }
    return changed ? { projects } : s
  }

/** Remove one key from a slice, keeping the group invariants of that slice. */
const closeKeyIn =
  (key: string) =>
  (s: ProjectTabs): ProjectTabs => {
    if (!s.groups.some((g) => g.entries.some((e) => e.key === key))) return s
    return prune({ ...s, groups: s.groups.map((g) => closeInGroup(g, key)) })
  }

export const useTabStore = create<TabStore>()(
  persist(
    (set) => ({
      projects: {},
      activeProjectId: null,

      setActiveProject: (projectId) =>
        set((s) => {
          if (s.activeProjectId === projectId) return s
          if (!projectId) return { activeProjectId: null }
          const projects = s.projects[projectId] ? s.projects : { ...s.projects, [projectId]: emptySlice() }
          return { projects, activeProjectId: projectId }
        }),

      open: (desc, opts) => {
        const background = !!opts?.background
        // Here rather than in the callers, so none of them can leave a freshly
        // opened tab hidden behind the mobile full-frame chat. A background
        // open is nobody's request to look: the chat stays in front.
        if (!background) useMobileView.getState().showEditor()
        set(
          onActive((s) => {
            const key = tabKey(desc)
            const group = s.groups.find((g) => g.id === opts?.groupId) ?? focusedIn(s)
            const existing = group.entries.find((e) => e.key === key)
            if (existing) {
              if (background) return s
              if (group.activeKey === key && s.focusedGroupId === group.id) return s
              return { groups: withGroup(s.groups, group.id, { activeKey: key }), focusedGroupId: group.id }
            }
            const entry: TabEntry = { key, desc, state: opts?.state ?? {} }
            // Behind the active tab, unless the group is empty: then this is
            // the tab the frame splits for, and it is active like any other.
            if (background && group.entries.length > 0) {
              return { ...s, groups: withGroup(s.groups, group.id, { entries: [...group.entries, entry] }) }
            }
            return {
              groups: withGroup(s.groups, group.id, { entries: [...group.entries, entry], activeKey: key }),
              focusedGroupId: group.id,
            }
          }),
        )
      },

      close: (groupId, key) =>
        set(
          onActive((s) => {
            const group = s.groups.find((g) => g.id === groupId)
            if (!group?.entries.some((e) => e.key === key)) return s
            return prune({ ...s, groups: withGroup(s.groups, groupId, closeInGroup(group, key)) })
          }),
        ),

      closeOthers: (groupId, key) =>
        set(
          onActive((s) => {
            const group = s.groups.find((g) => g.id === groupId)
            const entry = group?.entries.find((e) => e.key === key)
            if (!group || !entry || group.entries.length === 1) return s
            return { ...s, groups: withGroup(s.groups, groupId, { entries: [entry], activeKey: key }) }
          }),
        ),

      closeEverywhere: (desc) => set(everySlice(closeKeyIn(tabKey(desc)))),

      closeTabInProject: (projectId, key) => set(oneSlice(projectId, closeKeyIn(key))),

      removeProject: (projectId) =>
        set((s) => {
          if (!(projectId in s.projects)) return s
          const { [projectId]: _gone, ...projects } = s.projects
          return { projects }
        }),

      activate: (groupId, key) =>
        set(
          onActive((s) => {
            const group = s.groups.find((g) => g.id === groupId)
            if (!group?.entries.some((e) => e.key === key)) return s
            if (group.activeKey === key && s.focusedGroupId === groupId) return s
            return { groups: withGroup(s.groups, groupId, { activeKey: key }), focusedGroupId: groupId }
          }),
        ),

      deactivate: (groupId) =>
        set(
          onActive((s) => {
            const id = groupId ?? s.focusedGroupId
            if (!s.groups.some((g) => g.id === id)) return s
            return { groups: withGroup(s.groups, id, { activeKey: null }), focusedGroupId: id }
          }),
        ),

      focusGroup: (groupId) =>
        set(
          onActive((s) =>
            s.focusedGroupId !== groupId && s.groups.some((g) => g.id === groupId)
              ? { ...s, focusedGroupId: groupId }
              : s,
          ),
        ),

      moveTab: (src, dst) =>
        set(
          onActive((s) => {
            const from = s.groups.find((g) => g.id === src.groupId)
            const entry = from?.entries.find((e) => e.key === src.key)
            if (!from || !entry) return s
            if (src.groupId === dst.groupId) {
              const without = from.entries.filter((e) => e.key !== src.key)
              const at = Math.max(0, Math.min(dst.index, without.length))
              const entries = [...without.slice(0, at), entry, ...without.slice(at)]
              return { ...s, groups: withGroup(s.groups, from.id, { entries }) }
            }
            const to = s.groups.find((g) => g.id === dst.groupId)
            if (!to) return s
            const at = Math.max(0, Math.min(dst.index, to.entries.length))
            return landInGroup(s, closeInGroup(from, src.key), to, entry, at)
          }),
        ),

      splitRight: (groupId, key) => set(onActive((s) => sendToOtherGroup(s, groupId, key, true))),

      moveToOtherGroup: (groupId, key) => set(onActive((s) => sendToOtherGroup(s, groupId, key, false))),

      setTabState: (groupId, key, patch) =>
        set(
          onActive((s) => ({
            ...s,
            groups: s.groups.map((g) =>
              g.id === groupId
                ? {
                    ...g,
                    entries: g.entries.map((e) => (e.key === key ? { ...e, state: { ...e.state, ...patch } } : e)),
                  }
                : g,
            ),
          })),
        ),

      syncFromLocation: (resolved) =>
        set((root) => {
          // A location belongs to the project it names. Anything else is a stale
          // sync from a workspace that is on its way out.
          if (resolved.projectId !== root.activeProjectId) return root
          return onActive((s) => {
            const key = tabKey(resolved.desc)
            const focused = focusedIn(s)
            const holder = focused.entries.some((e) => e.key === key)
              ? focused
              : s.groups.find((g) => g.entries.some((e) => e.key === key))
            if (!holder) {
              const entry: TabEntry = { key, desc: resolved.desc, state: resolved.addressable }
              return {
                groups: withGroup(s.groups, focused.id, { entries: [...focused.entries, entry], activeKey: key }),
                focusedGroupId: focused.id,
              }
            }
            const entry = holder.entries.find((e) => e.key === key)!
            if (
              holder.activeKey === key &&
              s.focusedGroupId === holder.id &&
              Object.entries(resolved.addressable).every(([k, v]) => entry.state[k] === v)
            ) {
              return s
            }
            const entries = holder.entries.map((e) =>
              e.key === key ? { ...e, state: { ...e.state, ...resolved.addressable } } : e,
            )
            return { groups: withGroup(s.groups, holder.id, { entries, activeKey: key }), focusedGroupId: holder.id }
          })(root)
        }),
    }),
    {
      name: "pypsa-editor-tabs",
      // v1: network tabs moved from a row id to a record path, so a stored
      // network entry names nothing the new build can open.
      // v2: a session's first message no longer opens its Context tab; the
      // stored ones go once, so those projects come back with the chat
      // filling the frame instead of split on a tab nobody asked for.
      version: 2,
      migrate: (persisted, version) => {
        let next = persisted
        if (version < 1) next = dropEntriesOfKind(next, "network")
        if (version < 2) next = dropEntriesOfKind(next, "context")
        return next
      },
      partialize: ({ projects }) => ({ projects }),
      merge: (persisted, current) => ({ ...current, ...mergePersistedProjects(persisted) }),
    },
  ),
)

/** The focused network's record path, or undefined when the focused tab is not a network. */
export function useFocusedNetworkPath(): string | undefined {
  return useTabStore((s) => networkPathOf(activeEntry(focusedGroup(s))?.desc))
}

/** Whether the tab with `key` is on screen: the active entry of some group of the active project. */
export const isTabVisible = (key: string): boolean =>
  groupsOf(useTabStore.getState()).some((g) => g.activeKey === key)

/**
 * Whether the tab with `key` is on screen showing `section`: the active entry
 * of some group of the active project, with that section in its state. A tab
 * with no stored section shows its kind's default, which is never a board's.
 */
export const isSectionVisible = (key: string, section: string): boolean =>
  groupsOf(useTabStore.getState()).some(
    (g) => g.activeKey === key && g.entries.find((e) => e.key === key)?.state.section === section,
  )

/** Whether the tab with `key` is open at all in the active project, on screen or behind another. */
export const isTabOpen = (key: string): boolean =>
  groupsOf(useTabStore.getState()).some((g) => g.entries.some((e) => e.key === key))

/** Narrow a descriptor to its record path. The one place that knows the payload shape. */
export const networkPathOf = (d: TabDescriptor | undefined): string | undefined =>
  d?.kind === "network" ? d.path : undefined

/** The focused report, or undefined when the focused tab is not a report. */
export function useFocusedReportId(): string | undefined {
  return useTabStore((s) => reportIdOf(activeEntry(focusedGroup(s))?.desc))
}

/** Narrow a descriptor to its report id. The one place that knows the payload shape. */
export const reportIdOf = (d: TabDescriptor | undefined): string | undefined =>
  d?.kind === "report" ? d.reportId : undefined

/** Narrow a descriptor to its run id. The one place that knows the payload shape. */
export const runIdOf = (d: TabDescriptor | undefined): string | undefined =>
  d?.kind === "run" ? d.runId : undefined

/** Patch the focused tab's addressable state — how workspace panels act on whatever is focused. */
export function setFocusedTabState(patch: Partial<Record<AddressableField, string | null>>) {
  const s = useTabStore.getState()
  const g = focusedGroup(s)
  if (g.activeKey) s.setTabState(g.id, g.activeKey, patch)
}

/** Open (or focus) a tab in the focused group — the URL follows via UrlSync. */
export const openTab = (desc: TabDescriptor, opts?: OpenOptions) => useTabStore.getState().open(desc, opts)

/** Close an artifact everywhere — for entities that no longer exist. The URL follows. */
export const closeDeletedTab = (desc: TabDescriptor) => useTabStore.getState().closeEverywhere(desc)

/** Forget a deleted project's workspace, tabs and all. */
export const removeProjectTabs = (projectId: string) => useTabStore.getState().removeProject(projectId)
