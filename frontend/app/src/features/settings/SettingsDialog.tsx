/**
 * Settings, over whatever page is open: the sections that apply to this
 * deployment on the left (a strip above the pane on phones), the selected
 * one's content on the right, scrolling as a whole. Dismissing drops any
 * unsaved input with the unmount.
 */
import { useEffect, useState } from "react"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import type { SettingsSectionId } from "@/lib/settings-sections"
import { useAuth } from "@/stores/auth"
import { resolveSection, SETTINGS_SECTIONS, useLastSettingsSection } from "./sections"

export function SettingsDialog({
  section,
  open,
  onOpenChange,
}: {
  section?: SettingsSectionId
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { deploymentMode, mode } = useAuth()
  const sections = SETTINGS_SECTIONS.filter((s) => s.available({ deploymentMode, mode }))
  const { last, set: setLast } = useLastSettingsSection()
  const [selected, setSelected] = useState(() =>
    resolveSection(
      section,
      last,
      sections.map((s) => s.id),
    ),
  )
  useEffect(() => setLast(selected), [selected, setLast])

  const current = sections.find((s) => s.id === selected) ?? sections[0]

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="xl">
        <DialogHeader>
          <DialogTitle>Settings</DialogTitle>
        </DialogHeader>
        <div className="flex min-h-0 flex-1 flex-col gap-4 md:grid md:grid-cols-settings md:gap-8">
          <nav
            aria-label="Settings sections"
            className="-mx-1 flex shrink-0 gap-1 overflow-x-auto px-1 md:mx-0 md:flex-col md:overflow-visible md:px-0"
          >
            {sections.map((s) => (
              <Button
                key={s.id}
                variant={s.id === current.id ? "secondary" : "ghost"}
                size="sm"
                aria-current={s.id === current.id ? "page" : undefined}
                className="shrink-0 justify-start"
                onClick={() => setSelected(s.id)}
              >
                {s.label}
              </Button>
            ))}
          </nav>
          <section aria-labelledby="settings-section-title" className="min-h-0 flex-1 overflow-y-auto">
            <div className="mb-4 flex flex-col gap-1">
              <h2 id="settings-section-title" className="text-sm font-medium">
                {current.label}
              </h2>
              <p className="text-xs text-muted-foreground">{current.description}</p>
            </div>
            <current.Component />
          </section>
        </div>
      </DialogContent>
    </Dialog>
  )
}
