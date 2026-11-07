/** The Settings dialog's sections in display order, each gated on the modes it applies to. */
import type { ComponentType } from "react"
import { create } from "zustand"
import { SETTINGS_SECTION_IDS, type SettingsSectionId } from "@/lib/settings-sections"
import type { AuthMode, DeploymentMode } from "@/stores/auth"
import { AgentModelsPanel } from "@/features/admin"
import { AboutSection, AccountSection, GeneralSection } from "./panes"

export interface SettingsSectionDef {
  id: SettingsSectionId
  label: string
  description: string
  Component: ComponentType
  available: (auth: { deploymentMode: DeploymentMode; mode: AuthMode }) => boolean
}

/** Keyed by id, so an id without a section fails to compile. */
const DEFS: Record<SettingsSectionId, Omit<SettingsSectionDef, "id">> = {
  general: {
    label: "General",
    description: "The theme follows the OS by default.",
    Component: GeneralSection,
    available: () => true,
  },
  "assistant-model": {
    label: "Assistant model",
    description: "Any OpenAI-compatible endpoint.",
    Component: AgentModelsPanel,
    available: ({ deploymentMode }) => deploymentMode === "local",
  },
  account: {
    label: "Account",
    description: "Choose a new password for this account.",
    Component: AccountSection,
    available: ({ mode }) => mode === "authenticated",
  },
  about: {
    label: "About",
    description: "Build and session details.",
    Component: AboutSection,
    available: () => true,
  },
}

export const SETTINGS_SECTIONS: SettingsSectionDef[] = SETTINGS_SECTION_IDS.map((id) => ({
  id,
  ...DEFS[id],
}))

/** An explicit request wins, or General when this mode lacks it, then the last section used, then General. */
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
