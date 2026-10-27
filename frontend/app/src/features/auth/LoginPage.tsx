import { useState, type FormEvent } from "react"
import { Link, Navigate, useSearchParams } from "react-router"
import { Eye, EyeOff } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup, FieldLabel, FieldSeparator } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { IconButton } from "@/components/icon-button"
import pypsaLogo from "@/assets/pypsa-logo.svg"
import { ApiError, errorMessage } from "@/lib/api/client"
import { useLogin } from "@/lib/api/queries"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/stores/auth"
import type { paths } from "@/lib/api/schema"
import { safeNext } from "./next"

const OIDC_LOGIN_PATH = "/api/v1/auth/oidc/login" satisfies keyof paths

const OIDC_ERROR_MESSAGES: Record<string, string> = {
  oidc_failed: "Sign-in failed. Please try again.",
  provisioning_disabled: "Sign-ups via SSO are disabled.",
  email_conflict: "An account with this email already exists. Contact the admin.",
  account_pending: "Your account is awaiting approval by an administrator.",
  account_disabled: "Your account is disabled.",
}

/**
 * `code` comes straight from the URL, so a crafted `?error=toString` or
 * `?error=__proto__` must never resolve to an inherited Object.prototype
 * member instead of falling through to the generic message.
 */
function oidcErrorMessage(code: string | null): string | null {
  if (!code) return null
  return Object.hasOwn(OIDC_ERROR_MESSAGES, code)
    ? OIDC_ERROR_MESSAGES[code]
    : OIDC_ERROR_MESSAGES.oidc_failed
}

export default function LoginPage() {
  const { mode, setupRequired, registrationEnabled, passwordLoginEnabled, oidcEnabled, oidcProviderName } =
    useAuth()
  const [searchParams] = useSearchParams()
  const next = safeNext(searchParams.get("next"))
  const [identifier, setIdentifier] = useState("")
  const [password, setPassword] = useState("")
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState<string | null>(oidcErrorMessage(searchParams.get("error")))
  const login = useLogin()

  useDocumentTitle("Sign in")

  if (setupRequired) return <Navigate to="/setup" replace />
  if (mode === "authenticated" || mode === "single-user") return <Navigate to={next} replace />

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    try {
      await login.mutateAsync({ identifier, password })
      window.location.assign(next)
    } catch (err) {
      // A correct password on an unapproved account comes back 403 with code "account_pending".
      if (err instanceof ApiError && err.code === "account_pending") {
        setError("Your account is awaiting approval by an administrator.")
      } else if (err instanceof ApiError && err.status === 401) {
        setError("Incorrect username or password.")
      } else {
        setError(errorMessage(err))
      }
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
                {passwordLoginEnabled && (
                  <>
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
                          variant="muted"
                          size="icon-xs"
                          onClick={() => setShowPassword((v) => !v)}
                          className="absolute inset-y-0 right-1.5 my-auto"
                        >
                          {showPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                        </IconButton>
                      </div>
                    </Field>
                  </>
                )}
                {error && <FieldError>{error}</FieldError>}
                {passwordLoginEnabled && (
                  <Field>
                    <Button type="submit" className="w-full" disabled={login.isPending || login.isSuccess}>
                      Sign in
                    </Button>
                  </Field>
                )}
                {passwordLoginEnabled && oidcEnabled && <FieldSeparator>Or continue with</FieldSeparator>}
                {oidcEnabled && (
                  <Field>
                    <Button
                      type="button"
                      variant="outline"
                      className="w-full"
                      onClick={() =>
                        window.location.assign(
                          `${OIDC_LOGIN_PATH}?next=${encodeURIComponent(next)}`,
                        )
                      }
                    >
                      Sign in with {oidcProviderName}
                    </Button>
                  </Field>
                )}
              </FieldGroup>
              {passwordLoginEnabled && (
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
              )}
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
