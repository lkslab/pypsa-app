import { useState, type FormEvent } from "react"
import { Link, Navigate } from "react-router"
import { CheckCircle2, UserPlus } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { MIN_PASSWORD, PasswordInput } from "@/components/password-input"
import pypsaLogo from "@/assets/pypsa-logo.svg"
import { errorMessage } from "@/lib/api/client"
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
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState(false)
  const register = useRegister()

  useDocumentTitle("Register")

  // The store boots with mode "loading" and registrationEnabled false, so
  // deciding on either before /version resolves would bounce a fresh,
  // anonymous visit to /login before it ever saw this page.
  if (mode === "loading" || mode === "error") return null
  if (setupRequired) return <Navigate to="/setup" replace />
  if (mode === "authenticated" || mode === "single-user") return <Navigate to="/" replace />
  // Registration can be off even when auth is on; the route stays, the form does not.
  if (!registrationEnabled) return <Navigate to="/login" replace />

  const tooShort = password.length > 0 && password.length < MIN_PASSWORD
  const valid = username.trim() && email.trim() && password.length >= MIN_PASSWORD

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    setError(null)
    try {
      await register.mutateAsync({ username, email, password })
      setDone(true)
    } catch (err) {
      setError(errorMessage(err))
    }
  }

  return (
    <div className="grid min-h-svh lg:grid-cols-2">
      <div className="flex flex-col gap-4 p-6 md:p-10">
        <div className="flex justify-center gap-2 md:justify-start">
          <span className="flex items-center gap-2 font-medium">
            <img src={pypsaLogo} alt="" className="size-8" />
            PyPSA App
          </span>
        </div>
        <div className="flex flex-1 items-center justify-center">
          <div className="w-full max-w-xs">
            {done ? (
              <div className="flex flex-col items-center gap-4 text-center">
                <CheckCircle2 className="size-8 text-muted-foreground" />
                <p className="text-sm text-muted-foreground">
                  {approvalRequired
                    ? "Your account was created and is awaiting approval by an administrator. You will be able to sign in once it is approved."
                    : "Your account was created. You can log in now."}
                </p>
                <Button variant="outline" render={<Link to="/login" />}>
                  Back to sign in
                </Button>
              </div>
            ) : (
              <form onSubmit={submit} className="flex flex-col gap-6">
                <div className="flex flex-col items-center gap-2 text-center">
                  <h1 className="text-2xl font-bold">Create an account</h1>
                  <p className="text-sm text-balance text-muted-foreground">
                    {approvalRequired ? "New accounts need admin approval" : "You can sign in right away"}
                  </p>
                </div>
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
                  <Field>
                    <FieldLabel htmlFor="password">Password</FieldLabel>
                    <PasswordInput
                      id="password"
                      autoComplete="new-password"
                      value={password}
                      onChange={setPassword}
                      aria-invalid={tooShort}
                    />
                    {tooShort && <FieldError>At least {MIN_PASSWORD} characters.</FieldError>}
                  </Field>
                  {error && <FieldError>{error}</FieldError>}
                  <Field>
                    <Button type="submit" disabled={register.isPending || register.isSuccess || !valid}>
                      <UserPlus className="size-4" />
                      Create account
                    </Button>
                  </Field>
                </FieldGroup>
                <div className="text-center text-sm text-muted-foreground">
                  Already have an account?{" "}
                  <Link to="/login" className="font-medium text-foreground underline-offset-4 hover:underline">
                    Sign in
                  </Link>
                </div>
              </form>
            )}
          </div>
        </div>
      </div>
      <div className="relative hidden bg-muted lg:block">
        <div className="absolute inset-0 flex items-center justify-center p-24">
          <img src={pypsaLogo} alt="PyPSA" className="h-full w-full object-contain" />
        </div>
      </div>
    </div>
  )
}
