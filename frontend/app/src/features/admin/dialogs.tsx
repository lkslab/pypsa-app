/**
 * The admin form dialogs: creating a user, resetting a user's password and editing a user's wallet.
 */
import { useState, type FormEvent } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { DialogBody } from "@/components/DialogBody"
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
import { Switch } from "@/components/ui/switch"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { PasswordField } from "@/components/password-input"
import { isValidPassword } from "@/components/password-rule"
import type { UserRole } from "@/lib/api/types"
import { formatMoney, humanize } from "@/lib/format"
import {
  USER_ROLES,
  useAdminWallet,
  useCreateUser,
  useGrantCredit,
  useResetUserPassword,
  useUpdateWallet,
} from "@/lib/api/queries"
import type { WalletResponse } from "@/lib/api/types"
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
      {
        username: username.trim(),
        email: email.trim() || null,
        password,
        role,
      },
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
    reset.mutate({ userId: request.id, password }, { onSuccess: () => onOpenChange(false) })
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

const MICRO = 1_000_000

/** Currency text to micro-units. Blank is `null`, anything unparseable or negative is `undefined`. */
function toMicros(text: string): number | null | undefined {
  if (!text.trim()) return null
  const value = Number(text)
  if (!Number.isFinite(value) || value < 0) return undefined
  return Math.round(value * MICRO)
}

const fromMicros = (micros: number | null) => (micros === null ? "" : String(micros / MICRO))

export function UserWalletDialog({ request, onOpenChange }: DialogProps<"user-wallet">) {
  const { data: wallet } = useAdminWallet(request.id)
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Wallet</DialogTitle>
          <DialogDescription>Credit and spending limit of “{request.label}”.</DialogDescription>
        </DialogHeader>
        {wallet ? (
          <WalletForm userId={request.id} wallet={wallet} />
        ) : (
          <Loader2 className="size-4 animate-spin" aria-label="Loading wallet" />
        )}
      </DialogContent>
    </Dialog>
  )
}

function WalletForm({ userId, wallet }: { userId: string; wallet: WalletResponse }) {
  const [credit, setCredit] = useState(fromMicros(wallet.monthly_credit))
  const [hardLimit, setHardLimit] = useState(wallet.hard_limit)
  const [grantAmount, setGrantAmount] = useState("")
  const [note, setNote] = useState("")
  const update = useUpdateWallet(userId)
  const grant = useGrantCredit(userId)

  const monthlyCredit = toMicros(credit)
  const granted = toMicros(grantAmount)
  const grantValid = typeof granted === "number" && granted > 0

  const dirty = monthlyCredit !== wallet.monthly_credit || hardLimit !== wallet.hard_limit

  const save = (e: FormEvent) => {
    e.preventDefault()
    if (monthlyCredit === undefined || !dirty) return
    update.mutate({ monthly_credit: monthlyCredit, hard_limit: hardLimit })
  }

  const submitGrant = (e: FormEvent) => {
    e.preventDefault()
    if (!grantValid) return
    grant.mutate(
      { amount: granted, note: note.trim() || null },
      {
        onSuccess: () => {
          setGrantAmount("")
          setNote("")
        },
      },
    )
  }

  return (
    <>
      <DialogBody>
        <div className="flex flex-col gap-6">
          <dl className="grid grid-cols-fields gap-x-6 gap-y-1.5 text-sm">
            <dt className="text-muted-foreground">Balance</dt>
            <dd className="font-medium tabular-nums" data-testid="wallet-balance">
              {formatMoney(wallet.balance, wallet.currency)}
            </dd>
          </dl>
          <section className="flex flex-col gap-4">
            <h3 className="text-xs font-medium text-muted-foreground">Monthly credit</h3>
            <form onSubmit={save} className="flex flex-col gap-4">
              <Field>
                <FieldLabel htmlFor="wallet-credit">Amount ({wallet.currency})</FieldLabel>
                <Input
                  id="wallet-credit"
                  inputMode="decimal"
                  className="tabular-nums"
                  autoFocus
                  value={credit}
                  onChange={(e) => setCredit(e.target.value)}
                />
                <FieldDescription>
                  The balance is topped up to this each month. Empty means no credit.
                </FieldDescription>
              </Field>
              <Field orientation="horizontal">
                <Switch
                  id="wallet-hard-limit"
                  checked={hardLimit}
                  onCheckedChange={setHardLimit}
                  aria-label="Hard limit"
                />
                <FieldLabel htmlFor="wallet-hard-limit">Hard limit</FieldLabel>
              </Field>
              <FieldDescription>
                With a hard limit, runs and turns stop at a balance of zero. Without, they only
                warn.
              </FieldDescription>
              <Button
                type="submit"
                variant="outline"
                className="w-full md:w-auto md:self-end"
                disabled={monthlyCredit === undefined || !dirty || update.isPending}
              >
                {update.isPending && <Loader2 className="size-4 animate-spin" />}
                Save limits
              </Button>
            </form>
          </section>
          <section className="flex flex-col gap-4">
            <h3 className="text-xs font-medium text-muted-foreground">One-off grant</h3>
            <form onSubmit={submitGrant} className="flex flex-col gap-4">
              <Field>
                <FieldLabel htmlFor="wallet-grant">Amount ({wallet.currency})</FieldLabel>
                <Input
                  id="wallet-grant"
                  inputMode="decimal"
                  className="tabular-nums"
                  value={grantAmount}
                  onChange={(e) => setGrantAmount(e.target.value)}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="wallet-grant-note">
                  Note <span className="text-muted-foreground">(optional)</span>
                </FieldLabel>
                <Input
                  id="wallet-grant-note"
                  maxLength={500}
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                />
              </Field>
              <Button
                type="submit"
                variant="outline"
                className="w-full md:w-auto md:self-end"
                disabled={!grantValid || grant.isPending}
              >
                {grant.isPending && <Loader2 className="size-4 animate-spin" />}
                Grant credit
              </Button>
            </form>
          </section>
        </div>
      </DialogBody>
      <DialogFooter>
        <DialogClose render={<Button variant="outline" className="min-w-24" />}>Close</DialogClose>
      </DialogFooter>
    </>
  )
}
