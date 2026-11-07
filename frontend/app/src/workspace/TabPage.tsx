/**
 * The shared frame for every workspace tab pane (network, run, report). Falls
 * back to the kind's default section when the tab's stored value is stale or
 * removed, and (via `InsideTabPage`) refuses to render `SectionBar` nested
 * inside a section body.
 */
import { Suspense, useState, type ReactElement } from "react"
import { Spinner } from "@/components/ui/spinner"
import { useTabEntry } from "./hooks"
import { SectionBar } from "./SectionBar"
import { InsideTabPage } from "./section-context"
import type { TabKind } from "./types"

export function TabPage<D extends { kind: string }, E>({
  kind,
  entity,
}: {
  kind: TabKind<D, E>
  entity: E
}): ReactElement {
  // Not useTabField: single-section kinds (report) declare no section field.
  const { entry, setFields } = useTabEntry()
  const raw = entry.state.fields.section ?? ""
  const setSection = (v: string) => setFields({ section: v })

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
        <SectionBar
          sections={kind.sections}
          value={section}
          onChange={setSection}
          label="Sections"
        />
      )}
      <div className="min-h-0 flex-1">
        <InsideTabPage.Provider value={true}>
          <Suspense fallback={<Spinner />}>
            <Section entity={entity} />
          </Suspense>
        </InsideTabPage.Provider>
      </div>
    </div>
  )
}
