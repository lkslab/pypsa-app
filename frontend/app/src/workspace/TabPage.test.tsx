/**
 * TabPage's own contract, pinned in isolation. A section that renders its own
 * SectionBar is a bug (a nested bar, doubled "Sections" labels), so the
 * frame's context makes that throw instead of silently doubling up.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import type { ComponentType } from "react"
import type { TabDescriptor } from "./kinds"
import { SectionBar } from "./SectionBar"
import { TabPage } from "./TabPage"
import { TabProvider } from "./TabProvider"
import type { TabEntry, TabKind } from "./types"

function NestedSectionBar() {
  return (
    <SectionBar sections={[{ id: "a", label: "A" }]} value="a" onChange={() => {}} label="Nested" />
  )
}

function Marker({ entity }: { entity: string }) {
  return <p>section for {entity}</p>
}

function fakeKind(
  component: ComponentType<{ entity: string }>,
  defaultSection: string,
): TabKind<TabDescriptor, string> {
  return {
    sections: [
      { id: "one", label: "One", fields: [], component },
      { id: "two", label: "Two", fields: [], component },
    ],
    defaultSection: () => defaultSection,
  } as unknown as TabKind<TabDescriptor, string>
}

const NESTING_KIND = fakeKind(NestedSectionBar, "one")
const MARKER_KIND = fakeKind(Marker, "two")

const entry: TabEntry = {
  key: "network:e1",
  desc: { kind: "network", path: "e1", projectId: "A" },
  state: { fields: {}, scratch: {} },
}

describe("TabPage", () => {
  it("throws when a section renders its own SectionBar", () => {
    // React logs the expected rendering throw.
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

  it("falls back to the default section for a stale stored value", async () => {
    const stale: TabEntry = { ...entry, state: { fields: { section: "gone" }, scratch: {} } }
    render(
      <TabProvider groupId="g1" entry={stale} isFocused>
        <TabPage kind={MARKER_KIND} entity="e1" />
      </TabProvider>,
    )
    expect(await screen.findByText("section for e1")).toBeTruthy()
    expect(screen.getByRole("tab", { name: "Two" }).getAttribute("aria-selected")).toBe("true")
  })
})
