import { useState, type FormEvent } from "react"
import { Link, Navigate, useSearchParams } from "react-router"
import { Eye, EyeOff } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup, FieldLabel, FieldSeparator } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { IconButton } from "@/components/icon-button"
import pypsaLogo from "@/assets/pypsa-logo.svg"
import { api, ApiError, errorMessage, unwrap } from "@/lib/api/client"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/stores/auth"
import { safeNext } from "./next"

export default function LoginPage() {
  const { mode, setupRequired, registrationEnabled } = useAuth()
  const [searchParams] = useSearchParams()
  const next = safeNext(searchParams.get("next"))

  const [identifier, setIdentifier] = useState("")
  const [password, setPassword] = useState("")
  const [showPassword, setShowPassword] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useDocumentTitle("Sign in")

  if (setupRequired) return <Navigate to="/setup" replace />
  if (mode === "authenticated" || mode === "single-user") return <Navigate to={next} replace />

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setSubmitting(true)
    setError(null)
    try {
      unwrap(await api.POST("/api/v1/auth/login", { body: { identifier, password } }))
      window.location.assign(next)
    } catch (err) {
      // A correct password on an unapproved account comes back 403 "pending".
      if (err instanceof ApiError && err.status === 403 && err.detail === "pending") {
        setError("Your account is awaiting approval by an administrator.")
      } else if (err instanceof ApiError && err.status === 401) {
        setError("Incorrect username or password.")
      } else {
        setError(errorMessage(err))
      }
      setSubmitting(false)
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
            <form onSubmit={submit} className="flex flex-col gap-6">
              <div className="flex flex-col items-center gap-2 text-center">
                <h1 className="text-2xl font-bold">Sign in to your account</h1>
                <p className="text-sm text-balance text-muted-foreground">
                  Enter your credentials to continue
                </p>
              </div>
              <FieldGroup className="gap-7">
                <Field>
                  <FieldLabel htmlFor="identifier">Username or email</FieldLabel>
                  <Input
                    id="identifier"
                    autoComplete="username"
                    required
                    value={identifier}
                    onChange={(e) => setIdentifier(e.target.value)}
                  />
                </Field>
                <Field>
                  <div className="flex items-center">
                    <FieldLabel htmlFor="password">Password</FieldLabel>
                    <button
                      type="button"
                      onClick={() => toast.error("Password recovery is not available yet.")}
                      className="ml-auto text-sm text-muted-foreground underline-offset-4 hover:underline"
                    >
                      Forgot your password?
                    </button>
                  </div>
                  <div className="relative">
                    <Input
                      id="password"
                      type={showPassword ? "text" : "password"}
                      autoComplete="current-password"
                      required
                      className="pr-10"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                    />
                    <IconButton
                      label={showPassword ? "Hide password" : "Show password"}
                      type="button"
                      size="icon-xs"
                      onClick={() => setShowPassword((v) => !v)}
                      className="absolute inset-y-0 right-1.5 my-auto text-muted-foreground"
                    >
                      {showPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                    </IconButton>
                  </div>
                </Field>
                {error && <FieldError>{error}</FieldError>}
                <Field>
                  <Button type="submit" className="w-full" disabled={submitting}>
                    Sign in
                  </Button>
                </Field>
                <FieldSeparator>Or continue with</FieldSeparator>
                <Field>
                  <Button
                    type="button"
                    variant="outline"
                    className="w-full"
                    onClick={() => toast.error("GitHub login is not available yet.")}
                  >
                    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" className="size-4">
                      <path
                        fill="currentColor"
                        d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12"
                      />
                    </svg>
                    Sign in with GitHub
                  </Button>
                </Field>
              </FieldGroup>
              <div className="text-center text-sm text-muted-foreground">
                Don't have an account?{" "}
                {registrationEnabled ? (
                  <Link
                    to="/register"
                    className="font-medium text-foreground underline-offset-4 hover:underline"
                  >
                    Sign up
                  </Link>
                ) : (
                  <button
                    type="button"
                    onClick={() => toast.error("Sign up is not available yet.")}
                    className="font-medium text-foreground underline underline-offset-4"
                  >
                    Sign up
                  </button>
                )}
              </div>
            </form>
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
