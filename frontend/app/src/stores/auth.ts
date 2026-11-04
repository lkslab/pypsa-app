/**
 * Session and capability state: who is signed in, what the deployment allows,
 * and what this user may write. It lives here rather than under features/
 * because the shell chrome reads it the same way it reads tabs and panels, and
 * chrome must not reach into a feature. LoginPage is the feature; this is not.
 */
import { createContext, useContext } from "react"
import type { UserResponse, VersionResponse } from "@/lib/api/types"

/**
 * "single-user" is auth switched off: no login anywhere, everything owned. A
 * pending account can no longer hold a session, so there is no signed-in pending
 * mode. "error" is the session being unknowable — /auth/me failed for a reason
 * that is not an answer, so the shell can say so instead of spinning.
 */
export type AuthMode = "loading" | "authenticated" | "anonymous" | "single-user" | "error"

/** The assistant surface, lacking an LLM config or usable. */
export type AgentState = "unconfigured" | "ready"

/** A local single-user install or a shared server. */
export type DeploymentMode = "local" | "server"

export interface AuthState {
  mode: AuthMode
  /** Where the app is deployed. */
  deploymentMode: DeploymentMode
  user: UserResponse | null
  version: VersionResponse | null
  runsEnabled: boolean
  agent: AgentState
  /** Models users may pick for the assistant. The first entry is the default. */
  agentModels: string[]
  /** Code execution (assistant tool calls, report cells) is on. */
  execEnabled: boolean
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
  /** May act on other people's networks and runs. True in single-user mode, which owns everything. */
  isAdmin: boolean
  /** The administration surface is meaningful — there are other accounts to manage. */
  canAdminister: boolean
  /** May change the assistant's models: a system admin on a server, anyone on a local install. */
  canConfigureModels: boolean
  /** Which sharing settings are on, from `version.sharing`. Both false in local mode, where neither means anything. */
  sharing: { instanceVisible: boolean; memberLookup: boolean }
}

export const AuthContext = createContext<AuthState>({
  mode: "loading",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: false,
  agent: "unconfigured",
  agentModels: [],
  execEnabled: false,
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  canConfigureModels: false,
  sharing: { instanceVisible: false, memberLookup: false },
})

/**
 * The capability flags, read from the account's role. Single-user mode has no
 * account and owns everything.
 */
export function capabilities(
  mode: AuthMode,
  user: Pick<UserResponse, "role"> | null,
  deploymentMode: DeploymentMode,
): Pick<AuthState, "isAdmin" | "canAdminister" | "canConfigureModels"> {
  const admin = user?.role === "admin"
  return {
    isAdmin: mode === "single-user" || admin,
    canAdminister: mode === "authenticated" && admin,
    canConfigureModels: deploymentMode === "local" || (mode === "authenticated" && admin),
  }
}

export const useAuth = () => useContext(AuthContext)
