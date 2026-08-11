import { beforeEach, describe, expect, it } from "vitest"
import { DOCK_IDS, TOOL_DEFAULT_DOCK, TOOL_IDS } from "@/tools/types"
import { dockOfTool, normalize, useDockStore, type Docks } from "./docks"

const defaults = (): Docks => ({
  left: { tools: ["outline", "networks"], active: "networks", open: true },
  bottom: { tools: ["tasks", "runs"], active: "tasks", open: false },
  right: { tools: ["inspector", "assistant"], active: "inspector", open: false },
})

const allTools = (docks: Docks) => DOCK_IDS.flatMap((d) => docks[d].tools).sort()

beforeEach(() => {
  useDockStore.setState({ docks: defaults() })
})

describe("normalize", () => {
  it("places every registry tool exactly once", () => {
    expect(allTools(normalize(undefined))).toEqual([...TOOL_IDS].sort())
  })

  it("sends a tool missing from storage to its default dock", () => {
    const stored = defaults()
    stored.bottom.tools = stored.bottom.tools.filter((t) => t !== "runs")
    expect(normalize(stored)[TOOL_DEFAULT_DOCK.runs].tools).toContain("runs")
  })

  it("drops a tool id this build no longer knows", () => {
    const stored = defaults()
    stored.left.tools = ["outline", "viewlet-from-2024" as never, "networks"]
    // Tools this build knows but the stored state missed are appended, so the
    // assertion is about the unknown one going and the known ones keeping order.
    const tools = normalize(stored).left.tools
    expect(tools).not.toContain("viewlet-from-2024")
    expect(tools.slice(0, 2)).toEqual(["outline", "networks"])
  })

  it("keeps only the first copy when a tool is listed in two docks", () => {
    const stored = defaults()
    stored.right.tools = ["inspector", "assistant", "networks"]
    const result = normalize(stored)
    expect(result.left.tools).toContain("networks")
    expect(result.right.tools).not.toContain("networks")
    expect(allTools(result)).toEqual([...TOOL_IDS].sort())
  })

  it("repairs an active tool its dock no longer holds", () => {
    const stored = defaults()
    stored.left.active = "assistant"
    expect(normalize(stored).left.active).toBe("outline")
  })

  it("survives a persisted shape with the wrong types in it", () => {
    const junk = { left: { tools: "not-an-array", open: "yes" } } as unknown as Partial<Docks>
    const result = normalize(junk)
    expect(allTools(result)).toEqual([...TOOL_IDS].sort())
    expect(result.left.open).toBe(true) // fell back to the default, not the string
  })

  it("leaves a dock with no tools without an active one", () => {
    const stored = defaults()
    stored.right.tools = []
    stored.left.tools = ["outline", "networks", "inspector", "assistant"]
    expect(normalize(stored).right.active).toBeNull()
  })
})

describe("moveTool", () => {
  it("moves the tool, activates it and opens the destination", () => {
    useDockStore.getState().moveTool("networks", "right")
    const { docks } = useDockStore.getState()
    expect(docks.right.tools).toEqual(["inspector", "assistant", "networks"])
    expect(docks.right.active).toBe("networks")
    expect(docks.right.open).toBe(true)
    expect(docks.left.tools).toEqual(["outline"])
  })

  it("hands the source dock a new active tool when the moved one was active", () => {
    useDockStore.getState().moveTool("networks", "bottom")
    expect(useDockStore.getState().docks.left.active).toBe("outline")
  })

  it("inserts at the requested index", () => {
    useDockStore.getState().moveTool("networks", "bottom", 1)
    expect(useDockStore.getState().docks.bottom.tools).toEqual(["tasks", "networks", "runs"])
  })

  it("reorders within one dock without duplicating", () => {
    useDockStore.getState().moveTool("networks", "left", 0)
    expect(useDockStore.getState().docks.left.tools).toEqual(["networks", "outline"])
  })

  it("clamps an index past the end", () => {
    useDockStore.getState().moveTool("networks", "bottom", 99)
    expect(useDockStore.getState().docks.bottom.tools).toEqual(["tasks", "runs", "networks"])
  })
})

describe("revealTool", () => {
  it("opens whichever dock holds the tool and activates it", () => {
    useDockStore.getState().revealTool("runs")
    const { docks } = useDockStore.getState()
    expect(docks.bottom.open).toBe(true)
    expect(docks.bottom.active).toBe("runs")
  })

  it("follows the tool after a move rather than assuming its default dock", () => {
    useDockStore.getState().moveTool("runs", "right")
    useDockStore.setState((s) => ({ docks: { ...s.docks, right: { ...s.docks.right, open: false } } }))
    useDockStore.getState().revealTool("runs")
    expect(useDockStore.getState().docks.right.open).toBe(true)
    expect(useDockStore.getState().docks.bottom.open).toBe(false)
  })
})

describe("setActive", () => {
  it("activates a tool the dock holds", () => {
    useDockStore.getState().setActive("left", "outline")
    expect(useDockStore.getState().docks.left.active).toBe("outline")
  })

  it("ignores a tool the dock does not hold", () => {
    useDockStore.getState().setActive("left", "assistant")
    expect(useDockStore.getState().docks.left.active).toBe("networks")
  })
})

describe("dockOfTool", () => {
  it("reports where a tool currently lives", () => {
    expect(dockOfTool("inspector")).toBe("right")
    useDockStore.getState().moveTool("inspector", "left")
    expect(dockOfTool("inspector")).toBe("left")
  })
})
