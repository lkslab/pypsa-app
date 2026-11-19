import { Component, Suspense, useEffect, useMemo, type ReactNode } from "react"
import { retain } from "./attention"
import { kindOf, type TabDescriptor } from "./kinds"
import { groupsOf, useTabStore } from "./store"

/** Contains a failing watcher so it cannot take the frame down. */
class WatchBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    return this.state.failed ? null : this.props.children
  }
}

/**
 * One kind-declared `Watch` per distinct open tab of the active project, whichever
 * group or pane shows it. Mounted outside the editor `Activity`, so watchers keep
 * running while the chat fills the frame.
 */
export function TabWatchers() {
  const groups = useTabStore(groupsOf)
  const open = useMemo(() => {
    const byKey = new Map<string, TabDescriptor>()
    for (const g of groups)
      for (const e of g.entries) if (!byKey.has(e.key)) byKey.set(e.key, e.desc)
    return byKey
  }, [groups])
  // Tabs of other projects stay open in their slices, so their flags must outlive a switch.
  const projects = useTabStore((s) => s.projects)
  const everyKey = useMemo(
    () =>
      Object.values(projects).flatMap((p) => p.groups.flatMap((g) => g.entries.map((e) => e.key))),
    [projects],
  )
  // retain is a no-op when no key went stale.
  useEffect(() => retain(everyKey), [everyKey])

  return (
    <>
      {[...open].map(([key, desc]) => {
        const Watch = kindOf(desc).Watch as React.ComponentType<{ desc: TabDescriptor }> | undefined
        return Watch ? (
          <WatchBoundary key={key}>
            <Suspense fallback={null}>
              <Watch desc={desc} />
            </Suspense>
          </WatchBoundary>
        ) : null
      })}
    </>
  )
}
