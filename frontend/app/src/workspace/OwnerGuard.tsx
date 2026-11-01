import { useEffect, type ReactNode } from "react"
import { kindOf } from "./kinds"
import { useTabStore } from "./store"
import type { TabEntry } from "./types"

/**
 * Settles whose tab this is. An artifact that 404s closes its tab, one that
 * names another project moves to it. Either way the pane renders nothing in
 * the meantime, and an unknown owner leaves the pane to show its own loading.
 */
export function OwnerGuard({
  groupId,
  entry,
  children,
}: {
  groupId: string
  entry: TabEntry
  children: ReactNode
}) {
  const { projectId, missing } = kindOf(entry.desc).useOwner(entry.desc)
  const foreign = !!projectId && projectId !== entry.desc.projectId

  useEffect(() => {
    if (missing) useTabStore.getState().close(groupId, entry.key)
    else if (foreign) useTabStore.getState().relocate(groupId, entry.key, projectId)
  }, [missing, foreign, projectId, groupId, entry.key])

  return missing || foreign ? null : children
}
