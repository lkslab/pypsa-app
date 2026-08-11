import { useState, type FormEvent } from "react"
import { useQuery } from "@tanstack/react-query"
import { Navigate, useSearchParams } from "react-router"
import { KeyRound, LogIn } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Separator } from "@/components/ui/separator"
import { api, unwrap } from "@/lib/api/client"
import { showApiError } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { safeNext } from "./next"

export default function LoginPage() {
  const { mode } = useAuth()
  const [searchParams] = useSearchParams()
  const next = safeNext(searchParams.get("next"))

  const { data: providers } = useQuery({
    queryKey: ["auth-providers"],
    queryFn: async () => unwrap(await api.GET("/api/v1/auth/providers")),
  })

  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [submitting, setSubmitting] = useState(false)

  if (mode === "authenticated" || mode === "single-user") return <Navigate to={next} replace />

  const oauthProviders = providers?.providers.filter((p) => p.type === "oauth") ?? []
  // The backend labels the password provider "credentials" (backend/api/routes/auth.py).
  const passwordProvider = providers?.providers.some((p) => p.type === "credentials")

  const submitPassword = async (e: FormEvent) => {
    e.preventDefault()
    setSubmitting(true)
    try {
      unwrap(await api.POST("/api/v1/auth/login/password", { body: { email, password } }))
      window.location.assign(next)
    } catch (err) {
      showApiError(err)
      setSubmitting(false)
    }
  }

  return (
    <div className="flex h-full items-center justify-center bg-background">
      <div className="w-full max-w-sm rounded-xl border bg-card p-8">
        <div className="mb-6 flex flex-col items-center gap-2">
          <img src="/favicon.svg" alt="" className="size-10" />
          <h1 className="text-xl font-semibold">PyPSA App</h1>
          <p className="text-sm text-muted-foreground">Sign in to continue</p>
        </div>

        <div className="flex flex-col gap-2">
          {oauthProviders.map((p) => (
            <Button
              key={p.id}
              variant="outline"
              render={<a href={p.login_url ?? `/api/v1/auth/login/${p.id}`} />}
            >
              <LogIn className="size-4" />
              Continue with {p.name}
            </Button>
          ))}
        </div>

        {oauthProviders.length > 0 && passwordProvider && (
          <div className="my-4 flex items-center gap-3">
            <Separator className="flex-1" />
            <span className="text-xs text-muted-foreground">or</span>
            <Separator className="flex-1" />
          </div>
        )}

        {passwordProvider && (
          <form onSubmit={submitPassword} className="flex flex-col gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="email">Email</Label>
              <Input id="email" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
            <Button type="submit" disabled={submitting}>
              <KeyRound className="size-4" />
              Sign in
            </Button>
          </form>
        )}

        {providers && oauthProviders.length === 0 && !passwordProvider && (
          <p className="text-center text-sm text-muted-foreground">No login providers configured.</p>
        )}
      </div>
    </div>
  )
}
