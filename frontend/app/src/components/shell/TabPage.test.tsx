/**
 * TabPage's own contract, pinned in isolation. A section that renders its own
 * SectionBar is a bug (a nested bar, doubled "Sections" labels), so the
 * frame's context makes that throw instead of silently doubling up. A section
 * the unseen store flags for this tab carries the dot (lkslab/pypsa-app#495).
 */
import { render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { TabProvider } from "@/stores/tab-providers"
import type { TabEntry } from "@/stores/tabs"
import { markUnseen, useUnseenStore } from "@/stores/unseen"
import { SectionBar } from "./SectionBar"
import { TabPage } from "./TabPage"
import type { TabKindDescriptor } from "./tab-kind"

function NestedSectionBar() {
  return <SectionBar sections={[{ id: "a", label: "A" }]} value="a" onChange={() => {}} label="Nested" />
}

const NESTING_KIND: TabKindDescriptor<string> = {
  sections: [
    { id: "one", label: "One", component: NestedSectionBar },
    { id: "two", label: "Two", component: NestedSectionBar },
  ],
  defaultSection: () => "one",
}

const entry: TabEntry = { key: "network:e1", desc: { kind: "network", path: "e1" }, state: {} }

function Blank() {
  return null
}

const PLAIN_KIND: TabKindDescriptor<string> = {
  sections: [
    { id: "map", label: "Map", component: Blank },
    { id: "results", label: "Results", component: Blank },
  ],
  defaultSection: () => "map",
}

beforeEach(() => {
  useUnseenStore.setState({ keys: {}, baseline: {} })
})

describe("TabPage", () => {
  it("dots and tints the section the unseen store flags for this tab, and no other", () => {
    markUnseen("network:e1", "results")
    markUnseen("network:other", "map")
    render(
      <TabProvider groupId="g1" entry={entry} isFocused>
        <TabPage kind={PLAIN_KIND} entity="e1" />
      </TabProvider>,
    )
    const results = screen.getByRole("tab", { name: /results/i })
    expect(results).toHaveAttribute("data-unseen")
    expect(screen.getByRole("status", { name: "New results" })).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: /map/i })).not.toHaveAttribute("data-unseen")
    expect(screen.getAllByRole("status")).toHaveLength(1)
  })

  it("shows no dot with nothing unseen", () => {
    render(
      <TabProvider groupId="g1" entry={entry} isFocused>
        <TabPage kind={PLAIN_KIND} entity="e1" />
      </TabProvider>,
    )
    expect(screen.queryByRole("status")).not.toBeInTheDocument()
  })

  it("throws when a section renders its own SectionBar", () => {
    // React also logs the rendering throw to the console. Silence that expected noise.
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {})
    expect(() =>
      render(
        <TabProvider groupId="g1" entry={entry} isFocused>
          <TabPage kind={NESTING_KIND} entity="e1" />
        </TabProvider>,
      ),
    ).toThrow("SectionBar cannot nest inside a tab page section, make it a toolbar control")
    consoleError.mockRestore()
  })
})
