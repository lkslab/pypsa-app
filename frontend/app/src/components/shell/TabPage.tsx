/**
 * The shared frame for every workspace tab pane (network, run, report). Falls
 * back to the kind's default section when the tab's stored value is stale or
 * removed, and (via `InsideTabPage`) refuses to render `SectionBar` nested
 * inside a section body.
 */
import { useState, type ReactElement } from "react"
import { useTabEntry, useTabField } from "@/stores/tab-context"
import { unseenSectionsOf, useUnseenStore } from "@/stores/unseen"
import { SectionBar } from "./SectionBar"
import { InsideTabPage, type TabKindDescriptor } from "./tab-kind"

export function TabPage<E>({ kind, entity }: { kind: TabKindDescriptor<E>; entity: E }): ReactElement {
  const [raw, setSection] = useTabField("section", "")
  const { entry } = useTabEntry()
  // The sections whose board gained figures while off screen (lkslab/pypsa-app#495).
  const unseen = useUnseenStore((s) => unseenSectionsOf(s, entry.key))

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
        <SectionBar sections={kind.sections} value={section} onChange={setSection} label="Sections" unseen={unseen} />
      )}
      <div className="min-h-0 flex-1">
        <InsideTabPage.Provider value={true}>
          <Section entity={entity} />
        </InsideTabPage.Provider>
      </div>
    </div>
  )
}
