import { useEffect } from "react"
import { monitorForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { extractClosestEdge } from "@atlaskit/pragmatic-drag-and-drop-hitbox/closest-edge"
import { groupsOf, useTabStore } from "./store"

/** Drag payload of a tab. */
export interface TabDragData extends Record<string | symbol, unknown> {
  type: "tab"
  groupId: string
  key: string
  index: number
}

/** A drop past the last tab of a strip. */
export interface TailDropData extends Record<string | symbol, unknown> {
  type: "tail"
  groupId: string
}

/**
 * A drop on a group's content area. "split-right" moves the tab into a new
 * right group (VS Code's drag-to-edge); "center" moves it into this group.
 */
export interface ContentDropData extends Record<string | symbol, unknown> {
  type: "content"
  groupId: string
  region: "split-right" | "center"
}

export const isTabDragData = (data: Record<string | symbol, unknown>): data is TabDragData =>
  data.type === "tab"

/** What a drop should do to the store, or null for a drop that changes nothing. */
export type TabDropAction =
  | { kind: "move"; groupId: string; key: string; toGroupId: string; index: number }
  | { kind: "split-right"; groupId: string; key: string }
  | null

/**
 * Where a tab drop lands. Pure, and given the strip lengths rather than the
 * store, so every combination can be checked without a drag library or a
 * rendered strip: the index arithmetic here is the part that goes wrong.
 */
export function resolveTabDrop(
  src: TabDragData,
  targetData: Record<string | symbol, unknown>,
  edge: string | null,
  entryCount: (groupId: string) => number,
): TabDropAction {
  const move = (toGroupId: string, index: number): TabDropAction => ({
    kind: "move",
    groupId: src.groupId,
    key: src.key,
    toGroupId,
    index,
  })

  if (targetData.type === "tab") {
    const dst = targetData as TabDragData
    let at = dst.index + (edge === "right" ? 1 : 0)
    if (src.groupId === dst.groupId) {
      // Removing the tab first shifts everything after it left by one.
      if (src.index < at) at -= 1
      if (at === src.index) return null
    }
    return move(dst.groupId, at)
  }

  if (targetData.type === "tail") {
    const dst = targetData as TailDropData
    const count = entryCount(dst.groupId)
    if (src.groupId === dst.groupId && src.index === count - 1) return null
    return move(dst.groupId, count)
  }

  if (targetData.type === "content") {
    const dst = targetData as ContentDropData
    if (dst.region === "split-right")
      return { kind: "split-right", groupId: src.groupId, key: src.key }
    // Same-group center: the tab goes back where it was.
    if (src.groupId === dst.groupId) return null
    return move(dst.groupId, entryCount(dst.groupId))
  }

  return null
}

/**
 * The one resolver for every tab drop. Drop targets are self-describing
 * (tab edge, strip tail, content region); this turns whichever the pointer
 * landed on into the store mutation. Mounted once, in EditorArea.
 */
export function useTabDropMonitor() {
  useEffect(
    () =>
      monitorForElements({
        canMonitor: ({ source }) => isTabDragData(source.data),
        onDrop: ({ source, location }) => {
          const target = location.current.dropTargets[0]
          if (!target || !isTabDragData(source.data)) return
          const s = useTabStore.getState()
          const action = resolveTabDrop(
            source.data,
            target.data,
            extractClosestEdge(target.data),
            (groupId) => groupsOf(s).find((g) => g.id === groupId)?.entries.length ?? 0,
          )
          if (!action) return
          if (action.kind === "split-right") {
            s.moveToOtherGroup(action.groupId, action.key)
            return
          }
          s.moveTab(
            { groupId: action.groupId, key: action.key },
            { groupId: action.toGroupId, index: action.index },
          )
        },
      }),
    [],
  )
}
