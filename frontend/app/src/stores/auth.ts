/**
 * Session and capability state: who is signed in, what the deployment allows,
 * and what this user may write. It lives here rather than under features/
 * because the shell chrome reads it the same way it reads tabs and panels, and
 * chrome must not reach into a feature. LoginPage is the feature; this is not.
 */
import { createContext, useContext } from "react"
import type { UserResponse, VersionResponse } from "@/lib/api/types"
import { formatMoney } from "@/lib/format"

/**
 * With auth switched off there is no login anywhere and everything is owned, so
 * the mode is "authenticated" with `user: null` and `authEnabled: false`. A
 * pending account can no longer hold a session, so there is no signed-in pending
 * mode. "error" is the session being unknowable — /auth/me failed for a reason
 * that is not an answer, so the shell can say so instead of spinning.
 */
export type AuthMode = "loading" | "authenticated" | "anonymous" | "error"

/** The assistant surface, lacking an LLM config or usable. */
export type AgentState = "unconfigured" | "ready"

export type ModelManagement = "admin_page" | "settings_dialog" | null

export interface AuthState {
  mode: AuthMode
  /** Login exists at all (`version.auth.enabled`). False means no account, everything owned. */
  authEnabled: boolean
  /** Project files can be browsed and added from the server's disk. */
  localFiles: boolean
  /** The feedback inbox is available to the current user. */
  feedbackInbox: boolean
  /** Where the current user configures models, or null when they may not. */
  modelManagement: ModelManagement
  /** Where the instance settings page lives for the current user, or null when they may not open it. */
  instanceSettings: "admin_page" | "settings_dialog" | null
  /** Pixi resolves for in-process execution. True while `/version` loads. */
  pixiAvailable: boolean
  user: UserResponse | null
  version: VersionResponse | null
  runsEnabled: boolean
  agent: AgentState
  /** Models users may pick for the assistant. The first entry is the default. */
  agentModels: string[]
  /** Code execution (assistant tool calls, report cells) is on. */
  /** No admin account exists yet, so every route funnels to the setup screen. */
  setupRequired: boolean
  /** Self-service registration is open, so the login page offers a way to it. */
  registrationEnabled: boolean
  /** Password sign-in is offered. False on an SSO-only deployment. */
  passwordLoginEnabled: boolean
  /** SSO sign-in is offered. */
  oidcEnabled: boolean
  /** Login button label for SSO, e.g. "Sign in with Okta". Null when OIDC is off. */
  oidcProviderName: string | null
  /** The administration surface is meaningful — there are other accounts to manage. */
  canAdminister: boolean
  /** May change the assistant's models: derived from `modelManagement`. */
  canConfigureModels: boolean
  /** Which sharing settings are on, from `version.sharing`. Both false in local mode, where neither means anything. */
  sharing: { instanceVisible: boolean; memberLookup: boolean }
}

export const AuthContext = createContext<AuthState>({
  mode: "loading",
  authEnabled: false,
  localFiles: false,
  feedbackInbox: false,
  modelManagement: null,
  instanceSettings: null,
  pixiAvailable: true,
  user: null,
  version: null,
  runsEnabled: false,
  agent: "unconfigured",
  agentModels: [],
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  canAdminister: false,
  canConfigureModels: false,
  sharing: { instanceVisible: false, memberLookup: false },
})

/**
 * The capability flags: administration from the account's role, model
 * configuration from where `/version` says the user manages models.
 */
export function capabilities(
  mode: AuthMode,
  user: Pick<UserResponse, "role"> | null,
  modelManagement: ModelManagement,
): Pick<AuthState, "canAdminister" | "canConfigureModels"> {
  const admin = user?.role === "admin"
  return {
    canAdminister: mode === "authenticated" && admin,
    canConfigureModels: modelManagement !== null,
  }
}

export const useAuth = () => useContext(AuthContext)

/** `formatMoney` bound to the instance currency from the version endpoint. */
export function useMoney(): (micros: number) => string {
  const currency = useAuth().version?.currency ?? ""
  return (micros) => formatMoney(micros, currency)
}
