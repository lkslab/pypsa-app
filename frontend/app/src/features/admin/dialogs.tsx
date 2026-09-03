/**
 * The admin form dialogs: creating a user, resetting a user's password, and
 * creating or re-scoping a service account. A service account's token is shown
 * once on creation and never again, so that dialog holds the returned token
 * rather than reading it back from any list.
 */
import { useState, type FormEvent } from "react"
import { Check, Copy, Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { IconButton } from "@/components/icon-button"
import type { ServiceAccountCreatedResponse, UserRole } from "@/lib/api/client"
import { copyToClipboard } from "@/lib/clipboard"
import { humanize } from "@/lib/format"
import {
  USER_ROLES,
  useAdminBackends,
  useCreateServiceAccount,
  useCreateUser,
  useResetUserPassword,
  useSetServiceAccountBackends,
} from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"

/** The server rejects a shorter password with a 422, so the form gates on it first. */
const MIN_PASSWORD = 8

interface DialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function CreateUserDialog({ open, onOpenChange }: DialogProps) {
  const [username, setUsername] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [role, setRole] = useState<UserRole>("user")
  const create = useCreateUser()

  const tooShort = password.length > 0 && password.length < MIN_PASSWORD
  const valid = username.trim() && password.length >= MIN_PASSWORD

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    create.mutate(
      { username: username.trim(), email: email.trim() || null, password, role },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create user</DialogTitle>
          <DialogDescription>An active account with a password, in any role.</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <Field>
            <FieldLabel htmlFor="create-user-username">Username</FieldLabel>
            <Input
              id="create-user-username"
              autoFocus
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
          </Field>
          <Field>
            <FieldLabel htmlFor="create-user-email">Email</FieldLabel>
            <Input
              id="create-user-email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="user@example.org"
            />
          </Field>
          <Field>
            <FieldLabel htmlFor="create-user-password">Password</FieldLabel>
            <Input
              id="create-user-password"
              type="password"
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              aria-invalid={tooShort}
            />
            <FieldDescription>At least {MIN_PASSWORD} characters.</FieldDescription>
          </Field>
          <Field>
            <FieldLabel htmlFor="create-user-role">Role</FieldLabel>
            <Select value={role} onValueChange={(r) => setRole(r as UserRole)}>
              <SelectTrigger id="create-user-role" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {USER_ROLES.map((r) => (
                  <SelectItem key={r} value={r}>
                    {humanize(r)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>
              Cancel
            </DialogClose>
            <Button type="submit" className="min-w-24" disabled={!valid || create.isPending}>
              {create.isPending && <Loader2 className="size-4 animate-spin" />}
              Create user
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

type ResetRequest = Extract<DialogRequest, { kind: "resetPassword" }>

export function ResetPasswordDialog({
  request,
  open,
  onOpenChange,
}: DialogProps & { request: ResetRequest }) {
  const [password, setPassword] = useState("")
  const reset = useResetUserPassword()

  const tooShort = password.length > 0 && password.length < MIN_PASSWORD
  const valid = password.length >= MIN_PASSWORD

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    reset.mutate(
      { userId: request.id, password },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Reset password</DialogTitle>
          <DialogDescription>Set a new password for “{request.label}”.</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <Field>
            <FieldLabel htmlFor="reset-password">New password</FieldLabel>
            <Input
              id="reset-password"
              type="password"
              autoComplete="new-password"
              autoFocus
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              aria-invalid={tooShort}
            />
            <FieldDescription>At least {MIN_PASSWORD} characters.</FieldDescription>
          </Field>
          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>
              Cancel
            </DialogClose>
            <Button type="submit" className="min-w-24" disabled={!valid || reset.isPending}>
              {reset.isPending && <Loader2 className="size-4 animate-spin" />}
              Reset password
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

/** Vertical toggle list of backends, for assigning a service account. */
function BackendPicker({
  selected,
  onChange,
  autoFocusFirst,
}: {
  selected: string[]
  onChange: (ids: string[]) => void
  /** Only the edit dialog wants this, since it has no other field to land focus on. */
  autoFocusFirst?: boolean
}) {
  const { data: backends, isLoading } = useAdminBackends()

  if (isLoading) return <Spinner className="py-4" />
  if (!backends?.length)
    return (
      <Empty className="border-0 py-2">
        <EmptyHeader>
          <EmptyTitle>No backends configured.</EmptyTitle>
        </EmptyHeader>
      </Empty>
    )

  return (
    <ToggleGroup
      variant="outline"
      orientation="vertical"
      value={selected}
      onValueChange={onChange}
      className="w-full"
    >
      {backends.map((b, i) => (
        <ToggleGroupItem
          key={b.id}
          value={b.id}
          autoFocus={autoFocusFirst && i === 0}
          className="justify-start"
        >
          {b.name}
        </ToggleGroupItem>
      ))}
    </ToggleGroup>
  )
}

export function CreateServiceAccountDialog({ open, onOpenChange }: DialogProps) {
  const [name, setName] = useState("")
  const [expiresAt, setExpiresAt] = useState("")
  const [backendIds, setBackendIds] = useState<string[]>([])
  const [created, setCreated] = useState<ServiceAccountCreatedResponse | null>(null)
  const create = useCreateServiceAccount()

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim()) return
    create.mutate(
      {
        name: name.trim(),
        expires_at: expiresAt ? new Date(expiresAt).toISOString() : null,
        backend_ids: backendIds,
      },
      { onSuccess: setCreated },
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create service account</DialogTitle>
          <DialogDescription>
            A bot account with an API key, for scripts and other services.
          </DialogDescription>
        </DialogHeader>
        {created ? (
          <TokenReveal token={created.token} onDone={() => onOpenChange(false)} />
        ) : (
          <form onSubmit={submit} className="flex flex-col gap-4">
            <Field>
              <FieldLabel htmlFor="sa-name">Name</FieldLabel>
              <Input
                id="sa-name"
                autoFocus
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="ci-runner"
              />
            </Field>
            <Field>
              <FieldLabel htmlFor="sa-expires">Expires</FieldLabel>
              <Input
                id="sa-expires"
                type="date"
                value={expiresAt}
                onChange={(e) => setExpiresAt(e.target.value)}
              />
              <FieldDescription>Leave empty for a key that never expires.</FieldDescription>
            </Field>
            <Field>
              <FieldLabel>Backends</FieldLabel>
              <BackendPicker selected={backendIds} onChange={setBackendIds} />
            </Field>
            <DialogFooter>
              <DialogClose render={<Button variant="outline" className="min-w-24" />}>
                Cancel
              </DialogClose>
              <Button type="submit" className="min-w-24" disabled={!name.trim() || create.isPending}>
                {create.isPending && <Loader2 className="size-4 animate-spin" />}
                Create
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}

/** The one place the raw token appears. Once this closes it is gone for good. */
function TokenReveal({ token, onDone }: { token: string; onDone: () => void }) {
  const [copied, setCopied] = useState(false)

  const copy = async () => {
    if (await copyToClipboard(token, null)) {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    }
  }

  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs font-medium">
        Copy this token now. You will not be able to see it again.
      </p>
      <div className="flex items-center gap-2">
        <Input readOnly value={token} className="font-mono" />
        <IconButton label="Copy token" type="button" variant="outline" onClick={copy}>
          {copied ? <Check className="size-4" /> : <Copy className="size-4" />}
        </IconButton>
      </div>
      <DialogFooter>
        <Button type="button" className="min-w-24" onClick={onDone}>
          Done
        </Button>
      </DialogFooter>
    </div>
  )
}

type EditBackendsRequest = Extract<DialogRequest, { kind: "editServiceAccountBackends" }>

/** Order-independent, since what matters is which backends are picked, not the click order. */
const sameSelection = (a: string[], b: string[]) =>
  a.length === b.length && a.every((id) => b.includes(id))

export function EditServiceAccountBackendsDialog({
  request,
  open,
  onOpenChange,
}: DialogProps & { request: EditBackendsRequest }) {
  const [backendIds, setBackendIds] = useState<string[]>(request.backendIds)
  const save = useSetServiceAccountBackends()
  const unchanged = sameSelection(backendIds, request.backendIds)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (unchanged) return
    save.mutate(
      { id: request.id, backendIds },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Backends</DialogTitle>
          <DialogDescription>Which backends “{request.label}” may reach.</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <BackendPicker selected={backendIds} onChange={setBackendIds} autoFocusFirst />
          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>
              Cancel
            </DialogClose>
            <Button type="submit" className="min-w-24" disabled={unchanged || save.isPending}>
              {save.isPending && <Loader2 className="size-4 animate-spin" />}
              Save
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
