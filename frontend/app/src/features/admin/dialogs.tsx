/**
 * The admin form dialogs: creating a user and resetting a user's password.
 */
import { useState, type FormEvent } from "react"
import { Loader2 } from "lucide-react"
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
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { PasswordField } from "@/components/password-input"
import { isValidPassword } from "@/components/password-rule"
import type { UserRole } from "@/lib/api/types"
import { humanize } from "@/lib/format"
import { USER_ROLES, useCreateUser, useResetUserPassword } from "@/lib/api/queries"
import type { DialogProps } from "@/stores/dialogs"

export function CreateUserDialog({ onOpenChange }: DialogProps<"create-user">) {
  const [username, setUsername] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [role, setRole] = useState<UserRole>("member")
  const create = useCreateUser()

  const valid = username.trim() && isValidPassword(password)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    create.mutate(
      { username: username.trim(), email: email.trim() || null, password, role },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create user</DialogTitle>
          <DialogDescription>An active account with a password.</DialogDescription>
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
            <FieldLabel htmlFor="create-user-email">
              Email <span className="font-normal text-muted-foreground">(optional)</span>
            </FieldLabel>
            <Input
              id="create-user-email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="user@example.org"
            />
          </Field>
          <PasswordField
            id="create-user-password"
            label="Password"
            autoComplete="new-password"
            value={password}
            onChange={setPassword}
          />
          <Field>
            <FieldLabel>Role</FieldLabel>
            <ToggleGroup
              aria-label="Role"
              variant="segmented"
              value={[role]}
              onValueChange={(v) => v[0] && setRole(v[0] as UserRole)}
            >
              {USER_ROLES.map((r) => (
                <ToggleGroupItem key={r} value={r}>
                  {humanize(r)}
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
            {role === "admin" && (
              <FieldDescription>Admins manage users, backends and every project.</FieldDescription>
            )}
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

export function ResetPasswordDialog({ request, onOpenChange }: DialogProps<"reset-password">) {
  const [password, setPassword] = useState("")
  const reset = useResetUserPassword()

  const valid = isValidPassword(password)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    reset.mutate(
      { userId: request.id, password },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Reset password</DialogTitle>
          <DialogDescription>Set a new password for “{request.label}”.</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <PasswordField
            id="reset-password"
            label="New password"
            autoComplete="new-password"
            autoFocus
            value={password}
            onChange={setPassword}
          />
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
