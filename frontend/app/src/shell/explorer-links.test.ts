import { describe, expect, it } from "vitest"
import { buildLinkIndex, linkKey } from "./explorer-links"

describe("buildLinkIndex", () => {
  it("links both ways", () => {
    const run = { kind: "run", id: "r1" } as const
    const net = { kind: "network", id: "n1" } as const
    const index = buildLinkIndex([
      { ref: net, links: [run] },
      { ref: run, links: [] },
    ])
    expect(index.get(linkKey(net))).toEqual(new Set([linkKey(run)]))
    expect(index.get(linkKey(run))).toEqual(new Set([linkKey(net)]))
  })

  it("leaves an unlinked ref out", () => {
    expect(buildLinkIndex([{ ref: { kind: "run", id: "r1" }, links: [] }]).size).toBe(0)
  })
})
