import { useState, type FormEvent } from "react"
import { Navigate } from "react-router"
import { ShieldCheck } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { MIN_PASSWORD, PasswordInput } from "@/components/password-input"
import { PypsaIcon } from "@/components/PypsaIcon"
import { api, errorMessage, unwrap } from "@/lib/api/client"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/stores/auth"

export default function SetupPage() {
  const { setupRequired } = useAuth()

  const [username, setUsername] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useDocumentTitle("Set up")

  // Only reachable while the users table is empty; otherwise there is nothing to set up.
  if (!setupRequired) return <Navigate to="/" replace />

  const tooShort = password.length > 0 && password.length < MIN_PASSWORD
  const valid = username.trim() && email.trim() && password.length >= MIN_PASSWORD

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    setSubmitting(true)
    setError(null)
    try {
      unwrap(await api.POST("/api/v1/auth/setup", { body: { username, email, password } }))
      // The setup response sets the session cookie, so the new admin lands signed in.
      window.location.assign("/")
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
            <form onSubmit={submit} className="flex flex-col gap-6">
              <div className="flex flex-col items-center gap-2 text-center">
                <h1 className="text-2xl font-bold">Create the first admin</h1>
                <p className="text-sm text-balance text-muted-foreground">
                  This account administers the deployment.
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
                    <ShieldCheck className="size-4" />
                    Create admin account
                  </Button>
                </Field>
              </FieldGroup>
            </form>
          </div>
        </div>
      </div>
      <div className="relative hidden items-center justify-center bg-muted lg:flex">
        <PypsaIcon className="size-32 text-muted-foreground" />
      </div>
    </div>
  )
}
