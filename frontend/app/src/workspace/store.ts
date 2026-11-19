/**
 * Workspace editor tabs, arranged in one or two groups (VS Code editor groups)
 * per project. Every project keeps its own groups, and exactly one project is
 * active at a time, the one whose workspace is on screen.
 *
 * The store is the source of truth for a project's workspace only. The URL is
 * a projection of the focused group's active tab, maintained by UrlSync — the
 * only code that touches the router for tabs, mounted inside the project
 * workspace route. Components never navigate to switch or mutate tabs; they
 * call store actions and the URL follows. Content components read their own tab
 * through the tab context (./hooks.ts), never "the active tab".
 * Everything outside the workspace (lists, settings, admin) is ordinary
 * routing.
 */
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { persisted } from "@/lib/persisted"
import { isMobileViewport } from "@/hooks/use-mobile"
import {
  normalizeField,
  pushFields,
  tabHref,
  tabKey,
  type FieldPatch,
  type ResolvedTab,
} from "./codec"
import { DEFAULT_FRAME, type FrameState } from "./frame"
import { kindOf, type FieldName, type ScratchSection, type TabDescriptor } from "./kinds"
import { emptyTabs, parseWorkspace } from "./persistence"
import type { ScratchPatch, TabEntry, TabState } from "./types"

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

/** Apply a patch to stored fields: null, empty and default values delete the key. */
function applyFields(
  desc: TabDescriptor,
  fields: TabState["fields"],
  patch: FieldPatch,
): TabState["fields"] {
  const kind = kindOf(desc)
  const next = { ...fields }
  for (const [name, value] of Object.entries(patch) as [FieldName, string | null | undefined][]) {
    if (value === undefined) continue
    const stored = normalizeField(kind, name, value)
    if (stored === undefined) delete next[name]
    else next[name] = stored
  }
  return next
}

interface TabStore {
  /** Per project id, that project's editor groups. */
  projects: Record<string, ProjectTabs>
  /** The project whose workspace is mounted. Every action below is a no-op while null. */
  activeProjectId: string | null
  /** Switch the workspace to a project, minting an empty one on first visit. */
  setActiveProject: (projectId: string | null) => void
  /**
   * Where the router must go next, set by `open` on a foreign project and by
   * `relocate`. UrlSync consumes it, so it stays the only writer of the router.
   */
  redirect: { href: string; replace: boolean } | null
  clearRedirect: () => void
  /**
   * Move a tab whose artifact belongs to another project: drop it from the
   * active slice and send the router to the artifact's own project, fields kept.
   */
  relocate: (groupId: string, key: string, projectId: string) => void
  /**
   * Focus an existing tab in the target group (focused by default) or create one
   * there — even if the artifact is already open in the other group; that is how
   * a duplicate is made deliberately (VS Code semantics).
   */
  open: (desc: TabDescriptor, opts?: { groupId?: string }) => void
  /**
   * Append a tab to the focused group without taking focus, activating it only if the group has
   * no active tab.
   */
  openInBackground: (desc: TabDescriptor, fields?: FieldPatch) => void
  /**
   * Close a tab. The neighbor becomes active, an emptied non-sole group is
   * removed, and an emptied sole group stays as the empty workspace.
   */
  close: (groupId: string, key: string) => void
  /** Close every other tab in the group; the kept tab becomes active. */
  closeOthers: (groupId: string, key: string) => void
  /**
   * Tabs holding work that exists only in memory, by tab key and shared across
   * groups. Not persisted. Every close-like reducer prunes it to the open keys.
   */
  dirty: Record<string, true>
  markDirty: (key: string) => void
  clearDirty: (key: string) => void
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
  /** Patch a tab's URL-carried fields; null, empty and default values clear the field. */
  setFields: (groupId: string, key: string, patch: FieldPatch) => void
  /** Merge a patch (object or updater) into one scratch slot of a tab, against the slot as it is at call time. */
  setScratch: (groupId: string, key: string, section: ScratchSection, patch: ScratchPatch) => void
  /** Chat, panel sizes and the mobile view. Only chat and sizes persist. */
  frame: FrameState
  /** Flip the chat on the surface the viewport uses: `mobileView` below md, `chat` above. */
  toggleChat: () => void
  /** Show the chat likewise. */
  showChat: () => void
  setSizes: (surface: string, layout: unknown) => void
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
export const isEditorEmpty = (s: TabsRoot): boolean =>
  groupsOf(s).every((g) => g.entries.length === 0)

export const focusedGroupIdOf = (s: TabsRoot): string =>
  activeSlice(s)?.focusedGroupId ?? NO_GROUP.id

/** The focused group within a slice. Internal, for the reducers below. */
const focusedIn = (slice: ProjectTabs): TabGroup =>
  slice.groups.find((g) => g.id === slice.focusedGroupId) ?? slice.groups[0]

export const focusedGroup = (s: TabsRoot): TabGroup => {
  const slice = activeSlice(s)
  return slice ? focusedIn(slice) : NO_GROUP
}

export const activeEntry = (g: TabGroup): TabEntry | undefined =>
  g.entries.find((e) => e.key === g.activeKey)

/**
 * The URL the current state projects to, taken from the focused group's active
 * tab. The project root when there is none (the empty or deactivated
 * workspace) and "/" while no project is active.
 */
export function projectLocation(s: TabsRoot): string {
  const slice = activeSlice(s)
  if (!slice || !s.activeProjectId) return "/"
  const entry = activeEntry(focusedIn(slice))
  return entry ? tabHref(entry.desc, entry.state.fields) : `/projects/${s.activeProjectId}`
}

/** Identity of the projected location for history purposes: change = push, same = replace. */
export function historyKey(s: TabsRoot): string {
  const g = focusedGroup(s)
  const entry = activeEntry(g)
  const project = s.activeProjectId ?? ""
  if (!entry) return `${project}:${g.id}:none`
  const fields = pushFields(kindOf(entry.desc)).map((f) => entry.state.fields[f] ?? "")
  return [project, g.id, entry.key, ...fields].join("\u0000")
}

const mapEntry = (
  s: ProjectTabs,
  groupId: string,
  key: string,
  fn: (e: TabEntry) => TabEntry,
): ProjectTabs => ({
  ...s,
  groups: s.groups.map((g) =>
    g.id === groupId ? { ...g, entries: g.entries.map((e) => (e.key === key ? fn(e) : e)) } : g,
  ),
})

const newGroup = (
  id: string,
  entries: TabEntry[] = [],
  activeKey: string | null = null,
): TabGroup => ({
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
  const activeKey =
    g.activeKey === key ? ((entries[i] ?? entries[entries.length - 1])?.key ?? null) : g.activeKey
  return { ...g, entries, activeKey }
}

/**
 * Enforce the group invariants. Drop emptied groups, but keep one — only a sole
 * group may be empty (the empty workspace). Keep focus valid.
 */
function prune(s: ProjectTabs): ProjectTabs {
  let groups = s.groups.filter((g) => g.entries.length > 0)
  if (groups.length === 0) {
    // s.groups is never empty (emptyTabs and the persist merge guarantee it), so focusedIn resolves; only the filtered list can empty.
    groups = [newGroup(focusedIn(s).id)]
  }
  const focusedGroupId = groups.some((g) => g.id === s.focusedGroupId)
    ? s.focusedGroupId
    : groups[0].id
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
function landInGroup(
  s: ProjectTabs,
  source: TabGroup,
  dest: TabGroup,
  entry: TabEntry,
  at: number,
): ProjectTabs {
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
function sendToOtherGroup(
  s: ProjectTabs,
  groupId: string,
  key: string,
  copy: boolean,
): ProjectTabs {
  const from = s.groups.find((g) => g.id === groupId)
  const entry = from?.entries.find((e) => e.key === key)
  if (!from || !entry) return s
  const sent: TabEntry = copy
    ? { key, desc: entry.desc, state: structuredClone(entry.state) }
    : entry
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

/** `dirty` without the keys that are open in no project's groups. */
function openDirty(projects: TabStore["projects"], dirty: TabStore["dirty"]): TabStore["dirty"] {
  const keys = Object.keys(dirty)
  if (keys.length === 0) return dirty
  const open = new Set(
    Object.values(projects).flatMap((p) => p.groups.flatMap((g) => g.entries.map((e) => e.key))),
  )
  const kept = keys.filter((k) => open.has(k))
  return kept.length === keys.length
    ? dirty
    : Object.fromEntries(kept.map((k) => [k, true as const]))
}

/** Add the pruned `dirty` to a close-like reducer's result. */
function settle(s: TabStore, result: Partial<TabStore> | TabStore): Partial<TabStore> | TabStore {
  if (result === s) return s
  const next = { ...s, ...result }
  const dirty = openDirty(next.projects, next.dirty)
  return dirty === s.dirty ? result : { ...result, dirty }
}

/**
 * Run a reducer over the active project's slice. Every tab action goes through
 * here, which is what makes them all no-ops while no project is active.
 */
const onActive =
  (fn: (slice: ProjectTabs) => ProjectTabs) =>
  (s: TabStore): Partial<TabStore> | TabStore => {
    const id = s.activeProjectId
    if (!id) return s
    const slice = s.projects[id] ?? emptyTabs()
    const next = fn(slice)
    if (next === slice) return s
    return { projects: { ...s.projects, [id]: next } }
  }

/** Bring the editor forward, so a tab just opened is never hidden behind the mobile chat. */
const editorFirst = (s: TabStore): Partial<TabStore> | TabStore =>
  s.frame.mobileView === "editor" ? s : { frame: { ...s.frame, mobileView: "editor" } }

type Stored = Pick<TabStore, "projects"> & { frame: Pick<FrameState, "chat" | "sizes"> }

const persistOptions = persisted<TabStore, Stored>(
  "pypsa-workspace",
  (raw) => {
    const parsed = parseWorkspace(raw)
    // Hydration runs at store creation, so the default mobileView is the live one and is never written.
    return { projects: parsed.projects, frame: { ...DEFAULT_FRAME, ...parsed.frame } }
  },
  (s) => ({ projects: s.projects, frame: { chat: s.frame.chat, sizes: s.frame.sizes } }),
)

export const useTabStore = create<TabStore>()(
  persist(
    (set) => ({
      projects: {},
      activeProjectId: null,
      redirect: null,
      dirty: {},
      frame: DEFAULT_FRAME,

      toggleChat: () =>
        set((s) => ({
          frame: isMobileViewport()
            ? { ...s.frame, mobileView: s.frame.mobileView === "chat" ? "editor" : "chat" }
            : { ...s.frame, chat: !s.frame.chat },
        })),
      showChat: () =>
        set((s) => ({
          frame: isMobileViewport()
            ? { ...s.frame, mobileView: "chat" }
            : { ...s.frame, chat: true },
        })),
      setSizes: (surface, layout) =>
        set((s) => ({ frame: { ...s.frame, sizes: { ...s.frame.sizes, [surface]: layout } } })),

      markDirty: (key) =>
        set((s) => {
          if (s.dirty[key]) return s
          const open = Object.values(s.projects).some((p) =>
            p.groups.some((g) => g.entries.some((e) => e.key === key)),
          )
          return open ? { dirty: { ...s.dirty, [key]: true } } : s
        }),
      clearDirty: (key) =>
        set((s) => {
          if (!s.dirty[key]) return s
          const { [key]: _, ...dirty } = s.dirty
          return { dirty }
        }),

      clearRedirect: () => set((s) => (s.redirect ? { redirect: null } : s)),

      relocate: (groupId, key, projectId) =>
        set((s) => {
          // One redirect at a time: the guard's effect retries once it is consumed.
          if (s.redirect) return s
          const id = s.activeProjectId
          const slice = id ? s.projects[id] : undefined
          const group = slice?.groups.find((g) => g.id === groupId)
          const entry = group?.entries.find((e) => e.key === key)
          if (!id || !slice || !group || !entry) return s
          const next = prune({
            ...slice,
            groups: withGroup(slice.groups, groupId, closeInGroup(group, key)),
          })
          return settle(s, {
            projects: { ...s.projects, [id]: next },
            redirect: {
              href: tabHref({ ...entry.desc, projectId }, entry.state.fields),
              replace: true,
            },
          })
        }),

      setActiveProject: (projectId) =>
        set((s) => {
          if (s.activeProjectId === projectId) return s
          if (!projectId) return { activeProjectId: null }
          const projects = s.projects[projectId]
            ? s.projects
            : { ...s.projects, [projectId]: emptyTabs() }
          return { projects, activeProjectId: projectId }
        }),

      open: (desc, opts) => {
        set(editorFirst)
        if (desc.projectId !== useTabStore.getState().activeProjectId) {
          set({ redirect: { href: tabHref(desc), replace: false } })
          return
        }
        set(
          onActive((s) => {
            const key = tabKey(desc)
            const group = s.groups.find((g) => g.id === opts?.groupId) ?? focusedIn(s)
            const existing = group.entries.find((e) => e.key === key)
            if (existing) {
              if (group.activeKey === key && s.focusedGroupId === group.id) return s
              return {
                groups: withGroup(s.groups, group.id, { activeKey: key }),
                focusedGroupId: group.id,
              }
            }
            const entry: TabEntry = { key, desc, state: { fields: {}, scratch: {} } }
            return {
              groups: withGroup(s.groups, group.id, {
                entries: [...group.entries, entry],
                activeKey: key,
              }),
              focusedGroupId: group.id,
            }
          }),
        )
      },

      openInBackground: (desc, fields = {}) =>
        set(
          onActive((s) => {
            if (desc.projectId !== useTabStore.getState().activeProjectId) return s
            const key = tabKey(desc)
            if (s.groups.some((g) => g.entries.some((e) => e.key === key))) return s
            const group = focusedIn(s)
            const entry: TabEntry = {
              key,
              desc,
              state: { fields: applyFields(desc, {}, fields), scratch: {} },
            }
            return {
              ...s,
              groups: withGroup(s.groups, group.id, {
                entries: [...group.entries, entry],
                ...(group.activeKey === null ? { activeKey: key } : {}),
              }),
            }
          }),
        ),

      close: (groupId, key) =>
        set((root) =>
          settle(
            root,
            onActive((s) => {
              const group = s.groups.find((g) => g.id === groupId)
              if (!group?.entries.some((e) => e.key === key)) return s
              return prune({ ...s, groups: withGroup(s.groups, groupId, closeInGroup(group, key)) })
            })(root),
          ),
        ),

      closeOthers: (groupId, key) =>
        set((root) =>
          settle(
            root,
            onActive((s) => {
              const group = s.groups.find((g) => g.id === groupId)
              const entry = group?.entries.find((e) => e.key === key)
              if (!group || !entry || group.entries.length === 1) return s
              return {
                ...s,
                groups: withGroup(s.groups, groupId, { entries: [entry], activeKey: key }),
              }
            })(root),
          ),
        ),

      removeProject: (projectId) =>
        set((s) => {
          if (!(projectId in s.projects)) return s
          const { [projectId]: _gone, ...projects } = s.projects
          return settle(s, { projects })
        }),

      activate: (groupId, key) =>
        set(
          onActive((s) => {
            const group = s.groups.find((g) => g.id === groupId)
            if (!group?.entries.some((e) => e.key === key)) return s
            if (group.activeKey === key && s.focusedGroupId === groupId) return s
            return {
              groups: withGroup(s.groups, groupId, { activeKey: key }),
              focusedGroupId: groupId,
            }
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

      moveToOtherGroup: (groupId, key) =>
        set(onActive((s) => sendToOtherGroup(s, groupId, key, false))),

      setFields: (groupId, key, patch) =>
        set(
          onActive((s) =>
            mapEntry(s, groupId, key, (e) => ({
              ...e,
              state: { ...e.state, fields: applyFields(e.desc, e.state.fields, patch) },
            })),
          ),
        ),

      setScratch: (groupId, key, section, patch) =>
        set(
          onActive((s) =>
            mapEntry(s, groupId, key, (e) => {
              const current =
                (e.state.scratch[section] as Record<string, unknown> | undefined) ?? {}
              const next = typeof patch === "function" ? patch(current) : patch
              return {
                ...e,
                state: {
                  ...e.state,
                  scratch: { ...e.state.scratch, [section]: { ...current, ...next } },
                },
              }
            }),
          ),
        ),

      syncFromLocation: (resolved) =>
        set((root) => {
          if (root.frame.mobileView !== "editor") root = { ...root, ...editorFirst(root) }
          // A location belongs to the project it names. Anything else is a stale
          // sync from a workspace that is on its way out.
          if (resolved.desc.projectId !== root.activeProjectId) return root
          return onActive((s) => {
            const key = tabKey(resolved.desc)
            const focused = focusedIn(s)
            const holder = focused.entries.some((e) => e.key === key)
              ? focused
              : s.groups.find((g) => g.entries.some((e) => e.key === key))
            if (!holder) {
              const entry: TabEntry = {
                key,
                desc: resolved.desc,
                state: { fields: applyFields(resolved.desc, {}, resolved.fields), scratch: {} },
              }
              return {
                groups: withGroup(s.groups, focused.id, {
                  entries: [...focused.entries, entry],
                  activeKey: key,
                }),
                focusedGroupId: focused.id,
              }
            }
            const entry = holder.entries.find((e) => e.key === key)!
            const fields = applyFields(resolved.desc, entry.state.fields, resolved.fields)
            const kind = kindOf(resolved.desc)
            const inSync = (Object.keys(resolved.fields) as FieldName[]).every(
              (k) => entry.state.fields[k] === normalizeField(kind, k, resolved.fields[k]),
            )
            if (holder.activeKey === key && s.focusedGroupId === holder.id && inSync) return s
            const entries = holder.entries.map((e) =>
              e.key === key ? { ...e, state: { ...e.state, fields } } : e,
            )
            return {
              groups: withGroup(s.groups, holder.id, { entries, activeKey: key }),
              focusedGroupId: holder.id,
            }
          })(root)
        }),
    }),
    persistOptions,
  ),
)
