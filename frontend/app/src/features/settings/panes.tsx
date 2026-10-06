/** The Settings dialog's own section panes, the ones not borrowed from elsewhere. */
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

export function GeneralSection() {
  const { theme, setTheme } = useThemeStore()
  return (
    <ToggleGroup
      aria-label="Theme"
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
  )
}

/** Only offered when a real session exists, since single-user mode has no password. */
export function AccountSection() {
  const [current, setCurrent] = useState("")
  const [next, setNext] = useState("")
  const [confirm, setConfirm] = useState("")
  const [changed, setChanged] = useState(false)
  const change = useChangePassword()

  const mismatch = confirm.length > 0 && next !== confirm
  const tooShort = next.length > 0 && next.length < MIN_PASSWORD
  const valid = current.length > 0 && next.length >= MIN_PASSWORD && next === confirm

  /** Wraps a setter so the success line goes on the next edit. */
  const edit = (set: (v: string) => void) => (v: string) => {
    setChanged(false)
    set(v)
  }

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
          setChanged(true)
        },
      },
    )
  }

  return (
    <form onSubmit={submit} className="flex max-w-sm flex-col gap-4">
      <Field>
        <FieldLabel htmlFor="current-password">Current password</FieldLabel>
        <PasswordInput
          id="current-password"
          autoComplete="current-password"
          value={current}
          onChange={edit(setCurrent)}
        />
      </Field>
      <Field>
        <FieldLabel htmlFor="new-password">New password</FieldLabel>
        <PasswordInput
          id="new-password"
          autoComplete="new-password"
          value={next}
          onChange={edit(setNext)}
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
          onChange={edit(setConfirm)}
          aria-invalid={mismatch}
        />
        {mismatch && <FieldError>Passwords do not match.</FieldError>}
      </Field>
      <Button type="submit" className="w-fit" disabled={!valid || change.isPending}>
        {change.isPending && <Loader2 className="size-4 animate-spin" />}
        Change password
      </Button>
      {changed && (
        <p role="status" className="text-sm text-muted-foreground">
          Password changed.
        </p>
      )}
    </form>
  )
}

export function AboutSection() {
  const { version, mode, user } = useAuth()
  return (
    <dl className="grid grid-cols-fields gap-x-6 gap-y-1.5 text-sm wrap-anywhere">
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
  )
}
