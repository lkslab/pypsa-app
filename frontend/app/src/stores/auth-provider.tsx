/**
 * The session gate. Mode is driven by /version's auth capabilities first,
 * then /auth/me. An explicit auth.enabled:false is authenticated with no
 * user, setup pending funnels to /setup, and otherwise /auth/me answers 200
 * (authenticated) or 401 (anonymous). Anything else is `error` rather than a
 * splash that spins forever.
 */
import type { ReactNode } from "react"
import { useMe, useVersion } from "@/lib/api/queries"
import { AuthContext, capabilities, type AuthMode, type AuthState } from "@/stores/auth"

export function AuthProvider({ children }: { children: ReactNode }) {
  const { data: version, isError: versionError } = useVersion({ throwOnError: false })
  // Only an explicit enabled:false means auth is off, so stubs without the block still consult /auth/me.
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

  // Wait for /version so a deployment without auth never probes /auth/me (a 404).
  const { data: me, isError: meError } = useMe({
    enabled: !!version && !authDisabled && !setupRequired,
    throwOnError: false,
  })

  let mode: AuthMode
  if (versionError && !version) mode = "error"
  else if (!version) mode = "loading"
  else if (authDisabled) mode = "authenticated"
  else if (setupRequired) mode = "anonymous" // routing funnels this to /setup
  else if (meError && me === undefined) mode = "error"
  else if (me === undefined) mode = "loading"
  else mode = me === null ? "anonymous" : "authenticated"

  const user = me ?? null
  const modelManagement = version?.model_management ?? null
  const value: AuthState = {
    mode,
    authEnabled: auth?.enabled === true,
    localFiles: version?.local_files ?? false,
    feedbackInbox: version?.feedback_inbox ?? false,
    modelManagement,
    instanceSettings: version?.instance_settings ?? null,
    pixiAvailable: version?.pixi_available ?? true,
    user,
    version: version ?? null,
    runsEnabled: version?.runs_enabled ?? false,
    agent: version?.agent ?? "unconfigured",
    agentModels: version?.agent_models ?? [],
    setupRequired,
    registrationEnabled,
    passwordLoginEnabled,
    oidcEnabled,
    oidcProviderName,
    sharing,
    ...capabilities(mode, user, modelManagement),
  }

  return <AuthContext value={value}>{children}</AuthContext>
}
