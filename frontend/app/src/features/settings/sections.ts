/**
 * The Settings dialog's sections, in display order, each gated on the
 * deployment and auth mode it applies to, plus the session-only memory of
 * which one was open last.
 */
import type { ComponentType } from "react"
import { create } from "zustand"
import type { SettingsSectionId } from "@/lib/settings-sections"
import type { AuthMode, DeploymentMode } from "@/stores/auth"
import { AgentModelsPanel } from "./AgentModelsPanel"
import { AboutSection, AccountSection, GeneralSection } from "./panes"

export interface SettingsSectionDef {
  id: SettingsSectionId
  label: string
  description: string
  Component: ComponentType
  available: (auth: { deploymentMode: DeploymentMode; mode: AuthMode }) => boolean
}

export const SETTINGS_SECTIONS: SettingsSectionDef[] = [
  {
    id: "general",
    label: "General",
    description: "The theme follows the OS by default.",
    Component: GeneralSection,
    available: () => true,
  },
  {
    id: "assistant-model",
    label: "Assistant model",
    description: "Any OpenAI-compatible endpoint.",
    Component: AgentModelsPanel,
    available: ({ deploymentMode }) => deploymentMode === "local",
  },
  {
    id: "account",
    label: "Account",
    description: "Choose a new password for this account.",
    Component: AccountSection,
    available: ({ mode }) => mode === "authenticated",
  },
  {
    id: "about",
    label: "About",
    description: "Build and session details.",
    Component: AboutSection,
    available: () => true,
  },
]

/**
 * The section to open: an explicit request when it applies here, General when
 * it doesn't, otherwise the last one used when it still applies, else General.
 */
export function resolveSection(
  requested: SettingsSectionId | undefined,
  last: SettingsSectionId | null,
  available: readonly SettingsSectionId[],
): SettingsSectionId {
  if (requested) return available.includes(requested) ? requested : "general"
  if (last && available.includes(last)) return last
  return "general"
}

/** Not persisted, so a reload opens at General again. */
export const useLastSettingsSection = create<{
  last: SettingsSectionId | null
  set: (last: SettingsSectionId) => void
}>((set) => ({
  last: null,
  set: (last) => set({ last }),
}))
