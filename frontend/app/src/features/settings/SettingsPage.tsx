import { useState, type FormEvent } from "react"
import { Loader2, Monitor, Moon, Sun } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { MIN_PASSWORD, PasswordInput } from "@/components/password-input"
import { useChangePassword } from "@/lib/api/queries"
import { humanize } from "@/lib/format"
import { useAuth } from "@/stores/auth"
import { useThemeStore, type Theme } from "@/stores/theme"
import { AgentModelsPanel } from "./AgentModelsPanel"
import { SettingsSection } from "./SettingsSection"

/** Only shown when a real session exists, since single-user mode has no password. */
function ChangePasswordSection() {
  const [current, setCurrent] = useState("")
  const [next, setNext] = useState("")
  const [confirm, setConfirm] = useState("")
  const change = useChangePassword()

  const mismatch = confirm.length > 0 && next !== confirm
  const tooShort = next.length > 0 && next.length < MIN_PASSWORD
  const valid = current.length > 0 && next.length >= MIN_PASSWORD && next === confirm

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    change.mutate(
      { current_password: current, new_password: next },
      {
        onSuccess: () => {
          setCurrent("")
          setNext("")
          setConfirm("")
        },
      },
    )
  }

  return (
    <SettingsSection title="Change password" description="Choose a new password for this account.">
      <form onSubmit={submit} className="flex max-w-sm flex-col gap-4">
        <Field>
          <FieldLabel htmlFor="current-password">Current password</FieldLabel>
          <PasswordInput
            id="current-password"
            autoComplete="current-password"
            value={current}
            onChange={setCurrent}
          />
        </Field>
        <Field>
          <FieldLabel htmlFor="new-password">New password</FieldLabel>
          <PasswordInput
            id="new-password"
            autoComplete="new-password"
            value={next}
            onChange={setNext}
            aria-invalid={tooShort}
          />
          {tooShort && <FieldError>At least {MIN_PASSWORD} characters.</FieldError>}
        </Field>
        <Field>
          <FieldLabel htmlFor="confirm-password">Confirm new password</FieldLabel>
          <PasswordInput
            id="confirm-password"
            autoComplete="new-password"
            value={confirm}
            onChange={setConfirm}
            aria-invalid={mismatch}
          />
          {mismatch && <FieldError>Passwords do not match.</FieldError>}
        </Field>
        <Button type="submit" className="w-fit" disabled={!valid || change.isPending}>
          {change.isPending && <Loader2 className="size-4 animate-spin" />}
          Change password
        </Button>
      </form>
    </SettingsSection>
  )
}

export default function SettingsPage() {
  const { theme, setTheme } = useThemeStore()
  const { version, mode, user, deploymentMode } = useAuth()

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-4xl flex-col gap-2 px-6 py-10">
        <div className="flex flex-wrap items-end gap-4">
          <h1 className="text-2xl font-semibold tracking-tight">Settings</h1>
          <p className="text-sm text-muted-foreground">
            {deploymentMode === "local"
              ? "Appearance, assistant, and account for this session."
              : "Appearance and account for this session."}
          </p>
        </div>

        <div className="flex flex-col">
          <SettingsSection title="Appearance" description="Follows the OS by default.">
            <ToggleGroup
              variant="outline"
              value={[theme]}
              onValueChange={(v) => v[0] && setTheme(v[0] as Theme)}
              className="justify-start rounded-md"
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
          </SettingsSection>

          {deploymentMode === "local" && (
            <SettingsSection title="Assistant model" description="Any OpenAI-compatible endpoint.">
              <AgentModelsPanel />
            </SettingsSection>
          )}
          {mode === "authenticated" && <ChangePasswordSection />}

          <SettingsSection title="About" description="Build and session details.">
            <dl className="grid grid-cols-fields gap-x-6 gap-y-1.5 text-sm">
              <dt className="text-muted-foreground">App version</dt>
              <dd>{version?.version ?? "–"}</dd>
              <dt className="text-muted-foreground">PyPSA version</dt>
              <dd>{version?.pypsa_version ?? "–"}</dd>
              <dt className="text-muted-foreground">Mode</dt>
              <dd>{version?.mode ? humanize(version.mode) : "–"}</dd>
              <dt className="text-muted-foreground">Runs enabled</dt>
              <dd>{version?.runs_enabled ? "yes" : "no"}</dd>
              <dt className="text-muted-foreground">Session</dt>
              <dd>
                {mode === "single-user"
                  ? "single-user mode (authentication disabled)"
                  : (user
                      ? `${user.username} (${humanize(user.role)}, ${humanize(user.status)})`
                      : mode)}
              </dd>
            </dl>
          </SettingsSection>
        </div>
      </div>
    </div>
  )
}
