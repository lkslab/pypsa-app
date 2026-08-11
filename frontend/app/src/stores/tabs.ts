/**
 * Editor tabs, arranged in one or two groups (VS Code editor groups).
 *
 * The store is the source of truth. The URL is a projection of the focused
 * group's active tab, maintained by UrlSync — the only code that touches the
 * router for tabs. Components never navigate to switch or mutate tabs; they
 * call store actions and the URL follows. Content components read their own
 * tab through the tab context (stores/tab-context.tsx), never "the active tab".
 */
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { matchPath } from "react-router"

export type WorkspaceView = "map" | "tables"

/** Every opened artifact is a tab. Singletons have no payload. */
export type TabDescriptor =
  | { kind: "networks" }
  | { kind: "runs" }
  | { kind: "reports" }
  | { kind: "network"; networkId: string }
  | { kind: "run"; runId: string }
  | { kind: "report"; reportId: string }
  | { kind: "settings" }
  | { kind: "admin" }

/** Per-tab state keys that mirror the URL, as opposed to the store-only rest. */
export type AddressableField = "view" | "component" | "row" | "subTab" | "resource"

export interface TabEntry {
  key: string
  desc: TabDescriptor
  /** Per-tab state. Addressable slots mirror the URL; the rest is store-only. */
  state: Record<string, unknown>
  /** A preview tab (single click). It renders italic, and the next preview reuses its slot. */
  preview?: boolean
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

export const tabKey = (d: TabDescriptor): string =>
  d.kind === "network"
    ? `network:${d.networkId}`
    : d.kind === "run"
      ? `run:${d.runId}`
      : d.kind === "report"
        ? `report:${d.reportId}`
        : d.kind

/**
 * Addressable fields whose change is a history entry (like switching a page),
 * as opposed to a refinement of the current one (like selecting a row).
 */
const PUSH_FIELDS: Record<TabDescriptor["kind"], AddressableField[]> = {
  networks: [],
  runs: [],
  reports: [],
  network: ["view"],
  run: [],
  report: [],
  settings: [],
  admin: ["resource"],
}

/** Derived, so a new kind missed here cannot silently drop its persisted tabs. */
const KINDS = new Set(Object.keys(PUSH_FIELDS))
const isEntry = (e: unknown): e is TabEntry =>
  !!e &&
  typeof e === "object" &&
  typeof (e as TabEntry).key === "string" &&
  KINDS.has((e as TabEntry).desc?.kind)

const str = (v: unknown) => (typeof v === "string" && v ? v : null)

/** Serialize a tab's stored addressable state back into a URL. Inverse of resolveTab. */
export function tabPath(entry: TabEntry): string {
  const { desc, state } = entry
  switch (desc.kind) {
    case "networks":
      return "/networks"
    case "runs":
      return "/runs"
    case "reports":
      return "/reports"
    case "report":
      return `/reports/${desc.reportId}`
    case "settings":
      return "/settings"
    case "admin":
      return `/admin/${str(state.resource) ?? "users"}`
    case "run": {
      const sub = str(state.subTab)
      return `/runs/${desc.runId}${sub && sub !== "logs" ? `?tab=${sub}` : ""}`
    }
    case "network": {
      const params = new URLSearchParams({ view: str(state.view) ?? "map" })
      const component = str(state.component)
      const row = str(state.row)
      if (component) params.set("component", component)
      if (row) params.set("row", row)
      return `/networks/${desc.networkId}?${params}`
    }
  }
}

export interface ResolvedTab {
  desc: TabDescriptor
  /** URL-carried state merged into the tab entry on every sync. */
  addressable: Partial<Record<AddressableField, string | null>>
}

/** Resolve a location to the tab it addresses, or null for a route no tab speaks for. */
export function resolveTab(pathname: string, search = ""): ResolvedTab | null {
  const q = new URLSearchParams(search)
  if (pathname === "/networks") return { desc: { kind: "networks" }, addressable: {} }
  if (pathname === "/runs") return { desc: { kind: "runs" }, addressable: {} }
  if (pathname === "/reports") return { desc: { kind: "reports" }, addressable: {} }
  if (pathname === "/settings") return { desc: { kind: "settings" }, addressable: {} }

  const report = matchPath("/reports/:id", pathname)
  if (report?.params.id) {
    return { desc: { kind: "report", reportId: report.params.id }, addressable: {} }
  }

  const admin = matchPath("/admin/:resource", pathname)
  if (admin?.params.resource) {
    return { desc: { kind: "admin" }, addressable: { resource: admin.params.resource } }
  }
  const run = matchPath("/runs/:id", pathname)
  if (run?.params.id) {
    return { desc: { kind: "run", runId: run.params.id }, addressable: { subTab: q.get("tab") ?? "logs" } }
  }
  const network = matchPath("/networks/:id", pathname)
  if (network?.params.id) {
    const v = q.get("view")
    return {
      desc: { kind: "network", networkId: network.params.id },
      addressable: {
        // Reports left the network view for tabs of their own, so a link to the
        // old sub-view lands on the map rather than on nothing.
        view: v === "tables" ? v : "map",
        component: q.get("component"),
        row: q.get("row"),
      },
    }
  }
  return null
}

interface TabStore {
  /** Editor groups, left to right. At least one; only a sole group may be empty (see prune). */
  groups: TabGroup[]
  focusedGroupId: string
  /**
   * Focus an existing tab in the target group (focused by default) or create one
   * there — even if the artifact is already open in the other group; that is how
   * a duplicate is made deliberately (VS Code semantics).
   *
   * `preview` opens it in the group's single preview slot, replacing whatever sits
   * there. Opening the same tab again without it pins the tab.
   */
  open: (desc: TabDescriptor, opts?: { groupId?: string; preview?: boolean }) => void
  /**
   * Close a tab. The neighbor becomes active, an emptied non-sole group is
   * removed, and an emptied sole group stays as the empty workbench.
   */
  close: (groupId: string, key: string) => void
  /** Close every other tab in the group; the kept tab becomes active. */
  closeOthers: (groupId: string, key: string) => void
  /** Close an artifact's tabs in every group — for entities that no longer exist. */
  closeEverywhere: (desc: TabDescriptor) => void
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
  /** Patch a tab's state. Any state change pins a preview tab. */
  setTabState: (groupId: string, key: string, patch: Record<string, unknown>) => void
  /**
   * The only url -> store path. Idempotent, never navigates. Resolution order:
   * focused group, then the other group (focus follows — back/forward reveals
   * rather than duplicates), then create in the focused group. Never touches the
   * preview flag, because back/forward must not mutate it and URL-created tabs
   * are pinned.
   */
  syncFromLocation: (resolved: ResolvedTab) => void
}

type GroupsState = Pick<TabStore, "groups" | "focusedGroupId">

export const focusedGroup = (s: GroupsState): TabGroup =>
  s.groups.find((g) => g.id === s.focusedGroupId) ?? s.groups[0]

export const activeEntry = (g: TabGroup): TabEntry | undefined => g.entries.find((e) => e.key === g.activeKey)

/**
 * The URL the current state projects to, taken from the focused group's active
 * tab. "/" when there is none — the empty or deactivated workbench.
 */
export function projectLocation(s: GroupsState): string {
  const entry = activeEntry(focusedGroup(s))
  return entry ? tabPath(entry) : "/"
}

/** Identity of the projected location for history purposes: change = push, same = replace. */
export function historyKey(s: GroupsState): string {
  const g = focusedGroup(s)
  const entry = activeEntry(g)
  if (!entry) return `${g.id}:none`
  const fields = PUSH_FIELDS[entry.desc.kind].map((f) => str(entry.state[f]) ?? "")
  return [g.id, entry.key, ...fields].join("\u0000")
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
 * group may be empty (the empty workbench). Keep focus valid.
 */
function prune(s: GroupsState): GroupsState {
  let groups = s.groups.filter((g) => g.entries.length > 0)
  if (groups.length === 0) {
    // s.groups is never empty — defaultGroups and the persist merge both guarantee
    // it — so focusedGroup always resolves here. Only the filtered list can empty.
    groups = [newGroup(focusedGroup(s).id)]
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
function landInGroup(s: GroupsState, source: TabGroup, dest: TabGroup, entry: TabEntry, at: number): GroupsState {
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
function sendToOtherGroup(s: GroupsState, groupId: string, key: string, copy: boolean): GroupsState {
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

/**
 * Rebuild the persisted shape into something this build understands. A malformed
 * entry would crash tabPath or the icon lookup, so anything unrecognized is
 * dropped or repaired and the group invariants are re-established.
 */
export function mergePersistedGroups(persisted: unknown): GroupsState {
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
      const activeKey = entries.some((e) => e.key === g.activeKey) ? g.activeKey : (entries[0]?.key ?? null)
      return { id: g.id, entries, activeKey }
    })
  // Drop emptied groups, but a persisted sole empty group is a valid empty
  // workbench. Only junk with no groups at all falls back to the default.
  const nonEmpty = groups.filter((g) => g.entries.length > 0)
  groups = nonEmpty.length > 0 ? nonEmpty : groups.slice(0, 1)
  if (groups.length === 0) groups = defaultGroups().groups
  const focusedGroupId = groups.some((g) => g.id === p.focusedGroupId) ? (p.focusedGroupId as string) : groups[0].id
  return { groups, focusedGroupId }
}

const defaultGroups = (): GroupsState => {
  const networks: TabEntry = { key: tabKey({ kind: "networks" }), desc: { kind: "networks" }, state: {} }
  return { groups: [newGroup("g1", [networks], networks.key)], focusedGroupId: "g1" }
}

export const useTabStore = create<TabStore>()(
  persist(
    (set) => ({
      ...defaultGroups(),

      open: (desc, opts) =>
        set((s) => {
          const key = tabKey(desc)
          const group = s.groups.find((g) => g.id === opts?.groupId) ?? focusedGroup(s)
          const existing = group.entries.find((e) => e.key === key)
          if (existing) {
            // Opening a preview tab again without asking for preview pins it.
            const pin = existing.preview && !opts?.preview
            if (!pin && group.activeKey === key && s.focusedGroupId === group.id) return s
            const entries = pin
              ? group.entries.map((e) => (e.key === key ? { ...e, preview: false } : e))
              : group.entries
            return { groups: withGroup(s.groups, group.id, { entries, activeKey: key }), focusedGroupId: group.id }
          }
          const entry: TabEntry = { key, desc, state: {}, preview: !!opts?.preview }
          // One preview slot per group, so a new preview takes the old one's place.
          const slot = opts?.preview ? group.entries.findIndex((e) => e.preview) : -1
          const entries =
            slot === -1
              ? [...group.entries, entry]
              : group.entries.map((e, i) => (i === slot ? entry : e))
          return {
            groups: withGroup(s.groups, group.id, { entries, activeKey: key }),
            focusedGroupId: group.id,
          }
        }),

      close: (groupId, key) =>
        set((s) => {
          const group = s.groups.find((g) => g.id === groupId)
          if (!group?.entries.some((e) => e.key === key)) return s
          return prune({ ...s, groups: withGroup(s.groups, groupId, closeInGroup(group, key)) })
        }),

      closeOthers: (groupId, key) =>
        set((s) => {
          const group = s.groups.find((g) => g.id === groupId)
          const entry = group?.entries.find((e) => e.key === key)
          if (!group || !entry || group.entries.length === 1) return s
          return { groups: withGroup(s.groups, groupId, { entries: [entry], activeKey: key }) }
        }),

      closeEverywhere: (desc) =>
        set((s) => {
          const key = tabKey(desc)
          if (!s.groups.some((g) => g.entries.some((e) => e.key === key))) return s
          return prune({ ...s, groups: s.groups.map((g) => closeInGroup(g, key)) })
        }),

      activate: (groupId, key) =>
        set((s) => {
          const group = s.groups.find((g) => g.id === groupId)
          if (!group?.entries.some((e) => e.key === key)) return s
          if (group.activeKey === key && s.focusedGroupId === groupId) return s
          return { groups: withGroup(s.groups, groupId, { activeKey: key }), focusedGroupId: groupId }
        }),

      deactivate: (groupId) =>
        set((s) => {
          const id = groupId ?? s.focusedGroupId
          if (!s.groups.some((g) => g.id === id)) return s
          return { groups: withGroup(s.groups, id, { activeKey: null }), focusedGroupId: id }
        }),

      focusGroup: (groupId) =>
        set((s) =>
          s.focusedGroupId !== groupId && s.groups.some((g) => g.id === groupId)
            ? { focusedGroupId: groupId }
            : s,
        ),

      moveTab: (src, dst) =>
        set((s) => {
          const from = s.groups.find((g) => g.id === src.groupId)
          const entry = from?.entries.find((e) => e.key === src.key)
          if (!from || !entry) return s
          if (src.groupId === dst.groupId) {
            const without = from.entries.filter((e) => e.key !== src.key)
            const at = Math.max(0, Math.min(dst.index, without.length))
            const entries = [...without.slice(0, at), entry, ...without.slice(at)]
            return { groups: withGroup(s.groups, from.id, { entries }) }
          }
          const to = s.groups.find((g) => g.id === dst.groupId)
          if (!to) return s
          const at = Math.max(0, Math.min(dst.index, to.entries.length))
          return landInGroup(s, closeInGroup(from, src.key), to, entry, at)
        }),

      splitRight: (groupId, key) => set((s) => sendToOtherGroup(s, groupId, key, true)),

      moveToOtherGroup: (groupId, key) => set((s) => sendToOtherGroup(s, groupId, key, false)),

      setTabState: (groupId, key, patch) =>
        set((s) => ({
          groups: s.groups.map((g) =>
            g.id === groupId
              ? {
                  ...g,
                  // Working in a tab pins it, like typing in a VS Code preview editor.
                  entries: g.entries.map((e) =>
                    e.key === key ? { ...e, preview: false, state: { ...e.state, ...patch } } : e,
                  ),
                }
              : g,
          ),
        })),

      syncFromLocation: (resolved) =>
        set((s) => {
          const key = tabKey(resolved.desc)
          const focused = focusedGroup(s)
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
        }),
    }),
    {
      name: "pypsa-editor-tabs",
      version: 3,
      // Older shapes held a flat entry list or a hub slot. Open tabs are cheap to lose.
      migrate: () => defaultGroups(),
      partialize: ({ groups, focusedGroupId }) => ({ groups, focusedGroupId }),
      merge: (persisted, current) => ({ ...current, ...mergePersistedGroups(persisted) }),
    },
  ),
)

/** The focused group's active tab — what dock tools and the status bar follow. */
export function useFocusedTab(): TabEntry | undefined {
  return useTabStore((s) => activeEntry(focusedGroup(s)))
}

/** The focused network, or undefined when the focused tab is not a network. */
export function useFocusedNetworkId(): string | undefined {
  return useTabStore((s) => networkIdOf(activeEntry(focusedGroup(s))?.desc))
}

/** Narrow a descriptor to its network id. The one place that knows the payload shape. */
export const networkIdOf = (d: TabDescriptor | undefined): string | undefined =>
  d?.kind === "network" ? d.networkId : undefined

/** Patch the focused tab's addressable state — how dock tools act on whatever is focused. */
export function setFocusedTabState(patch: Partial<Record<AddressableField, string | null>>) {
  const s = useTabStore.getState()
  const g = focusedGroup(s)
  if (g.activeKey) s.setTabState(g.id, g.activeKey, patch)
}

/** Open (or focus) a tab in the focused group — the URL follows via UrlSync. */
export const openTab = (desc: TabDescriptor, opts?: { groupId?: string; preview?: boolean }) =>
  useTabStore.getState().open(desc, opts)

/** Close an artifact everywhere — for entities that no longer exist. The URL follows. */
export const closeDeletedTab = (desc: TabDescriptor) => useTabStore.getState().closeEverywhere(desc)
