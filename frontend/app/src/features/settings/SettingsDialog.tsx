/** Settings over the open page, its section list beside a pane that scrolls as a whole. */
import { useEffect, useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import type { DialogProps } from "@/stores/dialogs"
import { useAuth } from "@/stores/auth"
import { resolveSection, SETTINGS_SECTIONS, useLastSettingsSection } from "./sections"

export function SettingsDialog({ request, onOpenChange }: DialogProps<"settings">) {
  const { section } = request
  const { authEnabled, mode, modelManagement, instanceSettings } = useAuth()
  const sections = SETTINGS_SECTIONS.filter((s) =>
    s.available({ authEnabled, mode, modelManagement, instanceSettings }),
  )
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
  // Focus starts on the open section, not the first one, so only one item reads as current.
  const currentButton = useRef<HTMLButtonElement>(null)

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent size="xl" initialFocus={currentButton}>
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
                ref={s.id === current.id ? currentButton : undefined}
                variant={s.id === current.id ? "secondary" : "ghost"}
                size="sm"
                aria-current={s.id === current.id ? "page" : undefined}
                className="min-h-11 shrink-0 justify-start md:min-h-0"
                onClick={() => setSelected(s.id)}
              >
                {s.label}
              </Button>
            ))}
          </nav>
          <section
            aria-labelledby="settings-section-title"
            className="min-h-0 flex-1 overflow-y-auto"
          >
            <div className="mb-4 flex flex-col gap-1">
              <h3 id="settings-section-title" className="text-sm font-medium">
                {current.label}
              </h3>
              <p className="text-xs text-muted-foreground">{current.description}</p>
            </div>
            <current.Component />
          </section>
        </div>
      </DialogContent>
    </Dialog>
  )
}
