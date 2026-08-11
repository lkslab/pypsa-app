/**
 * The index arithmetic behind every tab and tool drag. Both resolvers take the
 * strip contents as an argument, so these are plain function calls — no drag
 * library, no rendered strip, no monitor to fake.
 */
import { describe, expect, it } from "vitest"
import { resolveTabDrop, type TabDragData } from "./use-tab-drop"
import { resolveToolDrop, type ToolDragData } from "./use-tool-drop"
import type { DockId, ToolId } from "@/tools/types"

const tab = (groupId: string, key: string, index: number): TabDragData => ({
  type: "tab",
  groupId,
  key,
  index,
})

/** Group "a" holds four tabs, group "b" holds two. */
const counts = (groupId: string) => (groupId === "a" ? 4 : 2)

describe("resolveTabDrop onto another tab", () => {
  it("drops on the left edge at the target's own index", () => {
    const action = resolveTabDrop(tab("b", "x", 0), tab("a", "t2", 2), "left", counts)
    expect(action).toEqual({ kind: "move", groupId: "b", key: "x", toGroupId: "a", index: 2 })
  })

  it("drops on the right edge just after the target", () => {
    const action = resolveTabDrop(tab("b", "x", 0), tab("a", "t2", 2), "right", counts)
    expect(action).toMatchObject({ index: 3 })
  })

  it("compensates for the gap the tab leaves when moving forward in its own strip", () => {
    // 0 → right of 2 reads as index 3, but removing it first makes that 2.
    const action = resolveTabDrop(tab("a", "t0", 0), tab("a", "t2", 2), "right", counts)
    expect(action).toMatchObject({ toGroupId: "a", index: 2 })
  })

  it("does not compensate when moving backward", () => {
    const action = resolveTabDrop(tab("a", "t3", 3), tab("a", "t1", 1), "left", counts)
    expect(action).toMatchObject({ index: 1 })
  })

  it("is a no-op when the tab lands back on itself", () => {
    expect(resolveTabDrop(tab("a", "t2", 2), tab("a", "t2", 2), "left", counts)).toBeNull()
  })

  it("is a no-op on the near edge of the next tab, which is the same slot", () => {
    expect(resolveTabDrop(tab("a", "t1", 1), tab("a", "t2", 2), "left", counts)).toBeNull()
  })

  it("keeps a same-index drop across groups, since nothing shifts", () => {
    const action = resolveTabDrop(tab("b", "x", 2), tab("a", "t2", 2), "left", counts)
    expect(action).toMatchObject({ toGroupId: "a", index: 2 })
  })
})

describe("resolveTabDrop onto a strip tail", () => {
  const tail = (groupId: string) => ({ type: "tail", groupId })

  it("appends to another group", () => {
    expect(resolveTabDrop(tab("b", "x", 0), tail("a"), null, counts)).toMatchObject({
      toGroupId: "a",
      index: 4,
    })
  })

  it("is a no-op for the tab already last in that strip", () => {
    expect(resolveTabDrop(tab("a", "t3", 3), tail("a"), null, counts)).toBeNull()
  })

  it("appends within the same strip from anywhere but the end", () => {
    expect(resolveTabDrop(tab("a", "t0", 0), tail("a"), null, counts)).toMatchObject({ index: 4 })
  })
})

describe("resolveTabDrop onto a content region", () => {
  const content = (groupId: string, region: "split-right" | "center") => ({
    type: "content",
    groupId,
    region,
  })

  it("splits right regardless of which group the pointer is over", () => {
    expect(resolveTabDrop(tab("a", "t0", 0), content("a", "split-right"), null, counts)).toEqual({
      kind: "split-right",
      groupId: "a",
      key: "t0",
    })
  })

  it("appends to the other group's strip on a center drop", () => {
    expect(resolveTabDrop(tab("b", "x", 0), content("a", "center"), null, counts)).toMatchObject({
      toGroupId: "a",
      index: 4,
    })
  })

  it("is a no-op dropping onto the group the tab is already in", () => {
    expect(resolveTabDrop(tab("a", "t0", 0), content("a", "center"), null, counts)).toBeNull()
  })
})

describe("resolveTabDrop on an unknown target", () => {
  it("does nothing rather than guessing", () => {
    expect(resolveTabDrop(tab("a", "t0", 0), { type: "something-else" }, null, counts)).toBeNull()
  })
})

const tool = (toolId: ToolId, fromDock: DockId): ToolDragData => ({
  type: "tool",
  toolId,
  fromDock,
})

const DOCK_TOOLS: Record<string, ToolId[]> = {
  left: ["outline", "networks"],
  bottom: ["tasks", "runs"],
  right: ["inspector", "assistant"],
}
const toolsIn = (dock: DockId) => DOCK_TOOLS[dock] ?? []

describe("resolveToolDrop onto a tool tab", () => {
  const at = (dock: DockId, toolId: ToolId) => ({ type: "tool-tab", dock, toolId })

  it("resolves the target's index from the full dock list, not the visible strip", () => {
    const action = resolveToolDrop(tool("tasks", "bottom"), at("left", "networks"), "left", toolsIn)
    expect(action).toEqual({ toolId: "tasks", dock: "left", index: 1 })
  })

  it("treats a bottom edge like a right edge, for the vertical rail", () => {
    const action = resolveToolDrop(tool("tasks", "bottom"), at("left", "networks"), "bottom", toolsIn)
    expect(action).toMatchObject({ index: 2 })
  })

  it("compensates for the gap when reordering inside one dock", () => {
    const action = resolveToolDrop(tool("outline", "left"), at("left", "networks"), "right", toolsIn)
    expect(action).toMatchObject({ index: 1 })
  })

  it("is a no-op when the tool lands back in its own slot", () => {
    expect(
      resolveToolDrop(tool("outline", "left"), at("left", "networks"), "left", toolsIn),
    ).toBeNull()
  })
})

describe("resolveToolDrop onto a dock tail", () => {
  const tail = (dock: DockId) => ({ type: "tool-tail", dock })

  it("appends to another dock", () => {
    expect(resolveToolDrop(tool("tasks", "bottom"), tail("right"), null, toolsIn)).toEqual({
      toolId: "tasks",
      dock: "right",
    })
  })

  it("is a no-op for the tool already last in that dock", () => {
    expect(resolveToolDrop(tool("runs", "bottom"), tail("bottom"), null, toolsIn)).toBeNull()
  })

  it("appends within the same dock from anywhere but the end", () => {
    expect(resolveToolDrop(tool("tasks", "bottom"), tail("bottom"), null, toolsIn)).toMatchObject({
      dock: "bottom",
    })
  })
})

describe("resolveToolDrop on an unknown target", () => {
  it("does nothing rather than guessing", () => {
    expect(resolveToolDrop(tool("tasks", "bottom"), { type: "tab" }, null, toolsIn)).toBeNull()
  })
})
