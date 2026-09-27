/**
 * TabPage's own contract, pinned in isolation: a section that renders its own
 * SectionBar is a bug (a nested bar, doubled "Sections" labels), so the
 * frame's context makes that throw instead of silently doubling up.
 */
import { render } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { TabProvider } from "@/stores/tab-providers"
import type { TabEntry } from "@/stores/tabs"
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

const entry: TabEntry = { key: "network:e1", desc: { kind: "network", networkId: "e1" }, state: {} }

describe("TabPage", () => {
  it("throws when a section renders its own SectionBar", () => {
    // React logs a rendering throw to the console in addition to surfacing it
    // here; silence that expected noise.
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
