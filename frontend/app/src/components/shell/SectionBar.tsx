/**
 * The text-only section bar `TabPage` renders above a kind's active section,
 * when the kind declares more than one. `shadcn/no-restyle` denies typography
 * classes on `Tabs*`, so the 13px trigger size, the trailing scroll fade and
 * the unseen tint come from the `[data-section-bar]` rules in `src/index.css`
 * instead of classes here.
 */
import { useContext } from "react"
import { UnseenDot } from "@/components/unseen-dot"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { InsideTabPage } from "./tab-kind"

export function SectionBar({
  sections,
  value,
  onChange,
  label,
  unseen,
}: {
  sections: readonly { id: string; label: string }[]
  value: string
  onChange: (id: string) => void
  label: string
  /** Sections holding figures not looked at yet (lkslab/pypsa-app#495): tinted, with a dot. */
  unseen?: Record<string, true>
}) {
  if (useContext(InsideTabPage)) {
    throw new Error("SectionBar cannot nest inside a tab page section, make it a toolbar control")
  }

  return (
    // The fade sits on this non-scrolling wrapper, since an ::after on the
    // scroller would scroll away with the tabs.
    <div data-section-bar className="relative shrink-0 border-b px-2 print:hidden">
      {/* pb-px fits the line variant's underline, which sits 1px below the list, and -mb-px lays it over the hairline. */}
      <div className="-mb-px overflow-x-auto pb-px">
        <Tabs value={value} onValueChange={(next) => onChange(next as string)}>
          <TabsList variant="line" aria-label={label}>
            {sections.map((section) => (
              <TabsTrigger key={section.id} value={section.id} data-unseen={unseen?.[section.id] ? "" : undefined}>
                {section.label}
                {unseen?.[section.id] && <UnseenDot label={`New ${section.label.toLowerCase()}`} />}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
      </div>
    </div>
  )
}
