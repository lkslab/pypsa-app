import { useLocation } from "react-router"
import { Group, Panel, Separator } from "react-resizable-panels"
import { resolveTab, useTabStore } from "@/stores/tabs"
import { EditorGroup } from "./EditorGroup"
import { useTabDropMonitor } from "./use-tab-drop"

/**
 * The editor groups: one full-size, or two side by side. A location the store
 * doesn't speak for (an unresolvable URL) renders as "not found" in the focused
 * group, without touching the URL — a stale link should say so, not silently
 * land somewhere else.
 */
export function EditorArea() {
  useTabDropMonitor()
  const groups = useTabStore((s) => s.groups)
  const focusedGroupId = useTabStore((s) => s.focusedGroupId)
  const { pathname, search } = useLocation()
  const notFound = pathname !== "/workspace" && !resolveTab(pathname, search)

  if (groups.length === 1) {
    return <EditorGroup group={groups[0]} notFound={notFound} />
  }

  const [left, right] = groups
  return (
    // Keyed by the group ids: a fresh split starts at 50/50 rather than
    // inheriting the layout of a split that no longer exists.
    <Group key={`${left.id}+${right.id}`} orientation="horizontal" className="h-full">
      <Panel id={left.id} minSize="20%">
        <EditorGroup group={left} notFound={notFound && left.id === focusedGroupId} />
      </Panel>
      <Separator className="w-px bg-chrome-border transition-colors hover:bg-primary/60" />
      <Panel id={right.id} minSize="20%">
        <EditorGroup group={right} notFound={notFound && right.id === focusedGroupId} />
      </Panel>
    </Group>
  )
}
