import { useState } from "react"
import { TriangleAlert } from "lucide-react"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { InstanceSettingsSkeleton } from "@/components/skeletons"
import { useInstanceSettings } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { SettingRow } from "./SettingRow"

/** Every instance setting in scope: a category rail and one form per category. */
export function InstanceSettings() {
  const { data } = useInstanceSettings()
  const [picked, setPicked] = useState<string | null>(null)
  if (!data) return <InstanceSettingsSkeleton />

  const category = picked ?? data.categories[0]
  const pending = data.fields.filter((f) => f.pending_restart)

  return (
    <div className="flex flex-col gap-4">
      {pending.length > 0 && (
        <Alert variant="warning">
          <TriangleAlert />
          <AlertDescription>
            Restart to apply {pending.map((f) => f.label).join(", ")}
          </AlertDescription>
        </Alert>
      )}
      <div className="flex min-w-0 flex-col gap-4 md:flex-row md:gap-8">
        <div className="relative min-w-0 max-md:after:pointer-events-none max-md:after:absolute max-md:after:inset-y-0 max-md:after:right-0 max-md:after:w-6 max-md:after:bg-gradient-to-r max-md:after:from-transparent max-md:after:to-background md:w-40 md:shrink-0">
          <nav
            aria-label="Setting categories"
            className="flex gap-1 overflow-x-auto max-md:border-b md:flex-col md:overflow-visible"
          >
            {data.categories.map((name) => (
              <button
                key={name}
                type="button"
                aria-current={name === category ? "true" : undefined}
                className={cn(
                  "min-h-11 shrink-0 whitespace-nowrap px-2.5 text-xs font-medium outline-none transition-colors focus-visible:ring-3 focus-visible:ring-ring/50 md:min-h-8 md:rounded-lg md:text-left md:text-sm",
                  "max-md:-mb-px max-md:border-b-2",
                  name === category
                    ? "text-foreground max-md:border-foreground md:bg-secondary"
                    : "text-muted-foreground max-md:border-transparent md:hover:bg-muted md:hover:text-foreground",
                )}
                onClick={() => setPicked(name)}
              >
                {name}
              </button>
            ))}
          </nav>
        </div>
        <form
          className="flex min-w-0 flex-1 flex-col divide-y"
          onSubmit={(e) => e.preventDefault()}
        >
          {data.fields
            .filter((f) => f.category === category)
            .map((f) => (
              <SettingRow key={f.name} field={f} />
            ))}
        </form>
      </div>
    </div>
  )
}
