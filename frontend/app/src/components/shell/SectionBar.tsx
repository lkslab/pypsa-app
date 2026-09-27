/**
 * The text-only section bar `TabPage` renders above a kind's active section,
 * when the kind declares more than one. `shadcn/no-restyle` denies typography
 * classes on `Tabs*`, so the 13px trigger size and the trailing scroll fade
 * come from the `[data-section-bar]` rules in `src/index.css` instead of
 * classes here.
 */
import { useContext } from "react"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { InsideTabPage } from "./tab-kind"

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
    // The fade lives on this element (`relative`, per the [data-section-bar]
    // rule), a non-scrolling wrapper around the actual scroller: an ::after
    // on the scroller itself would scroll away with the tabs instead of
    // staying put at the visible edge.
    <div data-section-bar className="relative shrink-0 border-b px-2 print:hidden">
      {/* overflow-y-clip alongside overflow-x-auto: left as overflow-y's
          default 'visible', the line variant's active-tab underline (a few px
          below the trigger's own box, see tabs.tsx) would overflow this 32px
          row and the browser's overflow-x/y coupling rule would promote
          overflow-y to 'auto' too, drawing an unwanted 1px vertical scrollbar. */}
      <div className="overflow-x-auto overflow-y-clip">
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
