/**
 * The session gate. Mode is driven by /version's auth capabilities first,
 * then /auth/me. An explicit auth.enabled:false is single-user, setup
 * pending funnels to /setup, and otherwise /auth/me answers 200
 * (authenticated) or 401 (anonymous). Anything else is `error` rather than a
 * splash that spins forever.
 */
import type { ReactNode } from "react"
import { useQuery } from "@tanstack/react-query"
import { useVersion } from "@/lib/api/queries"
import { AuthContext, capabilities, fetchMe, type AuthMode, type AuthState } from "@/stores/auth"

export function AuthProvider({ children }: { children: ReactNode }) {
  const { data: version } = useVersion()
  // version.auth carries whether login exists at all. Only an explicit
  // enabled:false is single-user. An absent block (feature-test stubs) still
  // consults /auth/me.
  const auth = version?.auth
  const authDisabled = auth?.enabled === false
  const setupRequired = auth?.enabled === true && auth.setup_required
  const registrationEnabled = auth?.registration_enabled ?? false
  const passwordLoginEnabled = auth?.password_login_enabled ?? true
  const oidcEnabled = auth?.oidc_enabled ?? false
  const oidcProviderName = auth?.oidc_provider_name ?? null
  const sharing = {
    instanceVisible: version?.sharing?.instance_visible ?? false,
    memberLookup: version?.sharing?.member_lookup ?? false,
  }

  const { data: me, isError } = useQuery({
    queryKey: ["me"],
    queryFn: fetchMe,
    staleTime: 5 * 60_000,
    retry: false,
    // No session exists with auth off, or before the first admin is created.
    enabled: !authDisabled && !setupRequired,
  })

  let mode: AuthMode
  if (!version) mode = "loading"
  else if (authDisabled) mode = "single-user"
  else if (setupRequired) mode = "anonymous" // routing funnels this to /setup
  else if (isError) mode = "error"
  else mode = me?.mode ?? "loading"

  const user = me?.user ?? null
  const deploymentMode = version?.mode ?? "server"
  const value: AuthState = {
    mode,
    deploymentMode,
    user,
    version: version ?? null,
    runsEnabled: version?.runs_enabled ?? false,
    agent: version?.agent ?? "unconfigured",
    agentModels: version?.agent_models ?? [],
    execEnabled: version?.exec_enabled ?? false,
    setupRequired,
    registrationEnabled,
    passwordLoginEnabled,
    oidcEnabled,
    oidcProviderName,
    sharing,
    ...capabilities(mode, user, deploymentMode),
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
