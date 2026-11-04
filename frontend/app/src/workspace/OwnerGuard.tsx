import { useEffect, type ReactNode } from "react"
import { kindOf } from "./kinds"
import { useTabStore } from "./store"
import type { TabEntry } from "./types"

/**
 * Settles whose tab this is. An artifact that names another project moves to
 * it and the pane renders nothing in the meantime; an unknown owner leaves the
 * pane to show its own loading. A 404 throws to the tab's boundary.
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
  const { projectId } = kindOf(entry.desc).useOwner(entry.desc)
  const foreign = !!projectId && projectId !== entry.desc.projectId

  useEffect(() => {
    if (foreign) useTabStore.getState().relocate(groupId, entry.key, projectId)
  }, [foreign, projectId, groupId, entry.key])

  return foreign ? null : children
}
