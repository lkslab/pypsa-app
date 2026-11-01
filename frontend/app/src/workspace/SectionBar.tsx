/**
 * The text-only section bar `TabPage` renders above a kind's active section,
 * when the kind declares more than one. `shadcn/no-restyle` denies typography
 * classes on `Tabs*`, so the 13px trigger size and the trailing scroll fade
 * come from the `[data-section-bar]` rules in `src/index.css` instead of
 * classes here.
 */
import { useContext } from "react"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { InsideTabPage } from "./section-context"

export function SectionBar({
  sections,
  value,
  onChange,
  label,
}: {
  sections: readonly { id: string; label: string }[]
  value: string
  onChange: (id: string) => void
  label: string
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
              <TabsTrigger key={section.id} value={section.id}>
                {section.label}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
      </div>
    </div>
  )
}
