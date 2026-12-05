/** The Settings dialog's sections in display order, each gated on the capabilities it needs. */
import type { ComponentType } from "react"
import { create } from "zustand"
import { SETTINGS_SECTION_IDS, type SettingsSectionId } from "@/lib/settings-sections"
import type { AuthState } from "@/stores/auth"
import { AgentModelsPanel } from "@/features/admin"
import { InstanceSettings } from "@/features/instance-settings"
import { UsageSection } from "@/features/usage"
import { AboutSection, AccountSection, GeneralSection } from "./panes"

export interface SettingsSectionDef {
  id: SettingsSectionId
  label: string
  description: string
  Component: ComponentType
  available: (
    auth: Pick<AuthState, "authEnabled" | "mode" | "modelManagement" | "instanceSettings">,
  ) => boolean
}

/** Keyed by id, so an id without a section fails to compile. */
const DEFS: Record<SettingsSectionId, Omit<SettingsSectionDef, "id">> = {
  general: {
    label: "General",
    description: "The theme follows the OS by default.",
    Component: GeneralSection,
    available: () => true,
  },
  instance: {
    label: "Instance",
    description: "Settings for this installation.",
    Component: InstanceSettings,
    available: ({ instanceSettings }) => instanceSettings === "settings_dialog",
  },
  "assistant-model": {
    label: "Assistant model",
    description: "Any OpenAI-compatible endpoint.",
    Component: AgentModelsPanel,
    available: ({ modelManagement }) => modelManagement === "settings_dialog",
  },
  account: {
    label: "Account",
    description: "Choose a new password for this account.",
    Component: AccountSection,
    available: ({ authEnabled, mode }) => authEnabled && mode === "authenticated",
  },
  usage: {
    label: "Usage",
    description: "What you used, by calendar month.",
    Component: UsageSection,
    available: ({ authEnabled, mode }) => !authEnabled || mode === "authenticated",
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

/** Picks the requested section, else the last used, falling back to General when unavailable. */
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
