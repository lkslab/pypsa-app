/**
 * The shared frame for every workspace tab pane (network, run, report). Reads
 * the "section" tab field, locks the kind's default for the tab's life on
 * first render, and falls back to it whenever the stored value names a
 * section the kind does not have (a stale link, a removed section). Renders
 * `SectionBar` only when the kind offers more than one section, then the
 * active section's component filling the rest. `InsideTabPage` is how
 * `SectionBar` refuses to render a second time inside a section body — a
 * section that needs its own switch belongs in its `Toolbar`, not a nested bar.
 */
import { createContext, useState, type ReactElement } from "react"
import { useTabField } from "@/stores/tab-context"
import { SectionBar } from "./SectionBar"
import type { TabKindDescriptor } from "./tab-kind"

export const InsideTabPage = createContext(false)

export function TabPage<E>({ kind, entity }: { kind: TabKindDescriptor<E>; entity: E }): ReactElement {
  const [raw, setSection] = useTabField("section", "")

  // useState's lazy initializer runs once, off the first entity this tab ever
  // saw, and never recomputes as entity changes underneath the same tab.
  const [defaultSection] = useState(() => kind.defaultSection(entity))

  const section = kind.sections.some((s) => s.id === raw) ? raw : defaultSection
  // section is either raw or defaultSection, both checked or produced against
  // kind.sections, so the find below always resolves.
  const active = kind.sections.find((s) => s.id === section)!
  const Section = active.component

  return (
    <div className="flex h-full min-h-0 flex-col">
      {kind.sections.length > 1 && (
        <SectionBar sections={kind.sections} value={section} onChange={setSection} label="Sections" />
      )}
      <div className="min-h-0 flex-1">
        <InsideTabPage.Provider value={true}>
          <Section entity={entity} />
        </InsideTabPage.Provider>
      </div>
    </div>
  )
}
