/**
 * The text-only section bar `TabPage` renders above a kind's active section,
 * when the kind declares more than one. `shadcn/no-restyle` denies typography
 * classes on `Tabs*`, so the 13px trigger size and the trailing scroll fade
 * come from the `[data-section-bar]` rules in `src/index.css` instead of
 * classes here.
 */
import { useContext } from "react"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { InsideTabPage } from "./TabPage"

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
    <div data-section-bar className="relative shrink-0 overflow-x-auto border-b px-2 print:hidden">
      <Tabs value={value} onValueChange={(next) => onChange(next as string)}>
        <TabsList variant="line" aria-label={label} className="h-8">
          {sections.map((section) => (
            <TabsTrigger key={section.id} value={section.id}>
              {section.label}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>
    </div>
  )
}
