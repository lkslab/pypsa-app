import { useState, type FormEvent } from "react"
import { Link, Navigate } from "react-router"
import { CheckCircle2, UserPlus } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { MIN_PASSWORD, PasswordInput } from "@/components/password-input"
import { PypsaIcon } from "@/components/PypsaIcon"
import { api, errorMessage, unwrap } from "@/lib/api/client"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/stores/auth"

export default function RegisterPage() {
  const { mode, setupRequired, registrationEnabled } = useAuth()

  const [username, setUsername] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState(false)

  useDocumentTitle("Register")

  if (setupRequired) return <Navigate to="/setup" replace />
  if (mode === "authenticated" || mode === "single-user") return <Navigate to="/" replace />
  // Registration can be off even when auth is on; the route stays, the form does not.
  if (!registrationEnabled) return <Navigate to="/login" replace />

  const tooShort = password.length > 0 && password.length < MIN_PASSWORD
  const valid = username.trim() && email.trim() && password.length >= MIN_PASSWORD

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    setSubmitting(true)
    setError(null)
    try {
      unwrap(await api.POST("/api/v1/auth/register", { body: { username, email, password } }))
      setDone(true)
    } catch (err) {
      setError(errorMessage(err))
      setSubmitting(false)
    }
  }

  return (
    <div className="grid min-h-svh lg:grid-cols-2">
      <div className="flex flex-col gap-4 p-6 md:p-10">
        <div className="flex justify-center gap-2 md:justify-start">
          <span className="flex items-center gap-2 font-medium">
            <div className="flex size-6 items-center justify-center rounded-md bg-primary text-primary-foreground">
              <PypsaIcon className="size-4" />
            </div>
            PyPSA App
          </span>
        </div>
        <div className="flex flex-1 items-center justify-center">
          <div className="w-full max-w-xs">
            {done ? (
              <div className="flex flex-col items-center gap-4 text-center">
                <CheckCircle2 className="size-8 text-muted-foreground" />
                <p className="text-sm text-muted-foreground">
                  Your account was created and is awaiting approval by an administrator. You will be
                  able to sign in once it is approved.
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
                    New accounts need admin approval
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
                    <Button type="submit" disabled={submitting || !valid}>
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
      <div className="relative hidden items-center justify-center bg-muted lg:flex">
        <PypsaIcon className="size-32 text-muted-foreground" />
      </div>
    </div>
  )
}
