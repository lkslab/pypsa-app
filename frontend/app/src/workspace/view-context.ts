import type { MessageContext, TabRef } from "@/lib/api/types"
import { activeEntry, focusedIn, useTabStore } from "./store"
import type { TabDescriptor } from "./kinds"

/** The API accepts at most this many open tabs. */
const MAX_OPEN = 50

const refOf = (desc: TabDescriptor): TabRef => {
  switch (desc.kind) {
    case "report":
      return { kind: "report", id: desc.reportId }
    case "network":
      return { kind: "network", id: desc.path }
    case "run":
      return { kind: "run", id: desc.runId }
  }
}

/**
 * What the project's workspace shows right now: the focused group's active
 * tab, and every other tab of the project (groups left to right, then tab
 * order, deduplicated). Read at send time, so it is not a hook.
 */
export function viewContext(projectId: string): MessageContext {
  const slice = useTabStore.getState().projects[projectId]
  if (!slice) return { focused: null, open: [] }
  const active = activeEntry(focusedIn(slice))
  const focused = active ? refOf(active.desc) : null
  const seen = new Set<string>(focused ? [`${focused.kind}:${focused.id}`] : [])
  const open: TabRef[] = []
  for (const g of slice.groups)
    for (const e of g.entries) {
      if (open.length >= MAX_OPEN) return { focused, open }
      const ref = refOf(e.desc)
      const key = `${ref.kind}:${ref.id}`
      if (seen.has(key)) continue
      seen.add(key)
      open.push(ref)
    }
  return { focused, open }
}
