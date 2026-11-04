/**
 * The session gate. Mode is driven by /version's auth capabilities first,
 * then /auth/me. An explicit auth.enabled:false is single-user, setup
 * pending funnels to /setup, and otherwise /auth/me answers 200
 * (authenticated) or 401 (anonymous). Anything else is `error` rather than a
 * splash that spins forever.
 */
import type { ReactNode } from "react"
import { useMe, useVersion } from "@/lib/api/queries"
import { AuthContext, capabilities, type AuthMode, type AuthState } from "@/stores/auth"

export function AuthProvider({ children }: { children: ReactNode }) {
  const { data: version, isError: versionError } = useVersion({ throwOnError: false })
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

  // No session exists with auth off, or before the first admin is created;
  // wait for /version so single-user mode never probes /auth/me (a 404 there).
  const { data: me, isError: meError } = useMe({
    enabled: !!version && !authDisabled && !setupRequired,
    throwOnError: false,
  })

  let mode: AuthMode
  if (versionError && !version) mode = "error"
  else if (!version) mode = "loading"
  else if (authDisabled) mode = "single-user"
  else if (setupRequired) mode = "anonymous" // routing funnels this to /setup
  else if (meError && me === undefined) mode = "error"
  else if (me === undefined) mode = "loading"
  else mode = me === null ? "anonymous" : "authenticated"

  const user = me ?? null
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

  return <AuthContext value={value}>{children}</AuthContext>
}
