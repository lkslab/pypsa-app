import { Monitor, Moon, Sun } from "lucide-react"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { useAuth } from "@/stores/auth"
import { useThemeStore, type Theme } from "@/stores/theme"

export default function SettingsPage() {
  const { theme, setTheme } = useThemeStore()
  const { version, mode, user } = useAuth()

  return (
    <div className="mx-auto flex h-full max-w-2xl flex-col gap-6 overflow-y-auto p-6">
      <h1 className="text-lg font-semibold">Settings</h1>

      <section className="rounded-lg border bg-card p-4">
        <h2 className="mb-3 font-medium">Appearance</h2>
        <ToggleGroup
          variant="outline"
          value={[theme]}
          onValueChange={(v) => v[0] && setTheme(v[0] as Theme)}
          className="justify-start"
        >
          <ToggleGroupItem value="light">
            <Sun className="size-4" />
            Light
          </ToggleGroupItem>
          <ToggleGroupItem value="dark">
            <Moon className="size-4" />
            Dark
          </ToggleGroupItem>
          <ToggleGroupItem value="system">
            <Monitor className="size-4" />
            System
          </ToggleGroupItem>
        </ToggleGroup>
      </section>

      <section className="rounded-lg border bg-card p-4">
        <h2 className="mb-3 font-medium">About</h2>
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1.5 text-sm">
          <dt className="text-muted-foreground">App version</dt>
          <dd>{version?.version ?? "–"}</dd>
          <dt className="text-muted-foreground">PyPSA version</dt>
          <dd>{version?.pypsa_version ?? "–"}</dd>
          <dt className="text-muted-foreground">Demo mode</dt>
          <dd>{version?.demo_mode ? "yes" : "no"}</dd>
          <dt className="text-muted-foreground">Runs enabled</dt>
          <dd>{version?.runs_enabled ? "yes" : "no"}</dd>
          <dt className="text-muted-foreground">Session</dt>
          <dd>
            {mode === "single-user"
              ? "single-user mode (authentication disabled)"
              : (user ? `${user.username} (${user.role})` : mode)}
          </dd>
        </dl>
      </section>
    </div>
  )
}
