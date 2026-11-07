import { useState, type FormEvent } from "react"
import { Link, Navigate } from "react-router"
import { UserPlus } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { PasswordField } from "@/components/password-input"
import { isValidPassword } from "@/components/password-rule"
import { useSubmit } from "@/components/use-submit"
import { AuthLayout } from "./AuthLayout"
import { useRegister } from "@/lib/api/queries"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/stores/auth"

export default function RegisterPage() {
  const { mode, setupRequired, registrationEnabled, version } = useAuth()
  // Approval off means the account is usable immediately, so the success screen must not promise a wait.
  const approvalRequired = version?.auth?.registration_approval ?? true

  const [username, setUsername] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [done, setDone] = useState(false)
  const register = useRegister()
  const { submit, pending, error } = useSubmit(register, { onSuccess: () => setDone(true) })

  useDocumentTitle("Register")

  // The store boots with mode "loading" and registrationEnabled false, so
  // deciding on either before /version resolves would bounce a fresh,
  // anonymous visit to /login before it ever saw this page.
  if (mode === "loading" || mode === "error") return null
  if (setupRequired) return <Navigate to="/setup" replace />
  if (mode === "authenticated" || mode === "single-user") return <Navigate to="/" replace />
  // Registration can be off even when auth is on; the route stays, the form does not.
  if (!registrationEnabled) return <Navigate to="/login" replace />

  const valid = username.trim() && email.trim() && isValidPassword(password)

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    void submit({ username, email, password })
  }

  if (done) {
    return (
      <AuthLayout
        title="Account created"
        description={
          approvalRequired
            ? "Your account was created and is awaiting approval by an administrator. You will be able to sign in once it is approved."
            : "Your account was created. You can log in now."
        }
      >
        <Button variant="outline" render={<Link to="/login" />}>
          Back to sign in
        </Button>
      </AuthLayout>
    )
  }

  return (
    <AuthLayout
      title="Create an account"
      description={
        approvalRequired ? "New accounts need admin approval" : "You can sign in right away"
      }
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-6">
        <FieldGroup>
          <Field>
            <FieldLabel htmlFor="username">Username</FieldLabel>
            <Input
              id="username"
              autoComplete="username"
              required
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
          </Field>
          <Field>
            <FieldLabel htmlFor="email">Email</FieldLabel>
            <Input
              id="email"
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </Field>
          <PasswordField
            id="password"
            label="Password"
            autoComplete="new-password"
            value={password}
            onChange={setPassword}
          />
          {error && <FieldError>{error}</FieldError>}
          <Field>
            <Button type="submit" disabled={pending || register.isSuccess || !valid}>
              <UserPlus className="size-4" />
              Create account
            </Button>
          </Field>
        </FieldGroup>
        <div className="text-center text-sm text-muted-foreground">
          Already have an account?{" "}
          <Link
            to="/login"
            className="font-medium text-foreground underline-offset-4 hover:underline"
          >
            Sign in
          </Link>
        </div>
      </form>
    </AuthLayout>
  )
}
