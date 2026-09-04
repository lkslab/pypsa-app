/**
 * The section tab row that sits directly below the IdentityBar on section
 * surfaces (runs: Overview, Logs, Workflow, Outputs, Config). Stateless and
 * controlled, it renders the tab row only. The caller mounts the active
 * section body below so a body appears only while its tab shows.
 */
import type { ReactNode } from "react"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { cn } from "@/lib/utils"

export interface SectionDef {
  id: string
  label: string
  /** Trailing marker after the label, e.g. the failure dot on the Workflow tab. */
  indicator?: ReactNode
}

export function SectionTabs({
  sections,
  value,
  onChange,
  className,
}: {
  sections: SectionDef[]
  value: string
  onChange: (id: string) => void
  className?: string
}) {
  return (
    <Tabs
      value={value}
      onValueChange={(next) => onChange(next as string)}
      className={cn("shrink-0 overflow-x-auto", className)}
    >
      <TabsList variant="line" className="m-2 shrink-0">
        {sections.map((section) => (
          <TabsTrigger key={section.id} value={section.id}>
            {section.label}
            {section.indicator}
          </TabsTrigger>
        ))}
      </TabsList>
    </Tabs>
  )
}
