/** The Settings dialog's section ids, outside the feature so the dialog store can import them. */
export const SETTINGS_SECTION_IDS = ["general", "assistant-model", "account", "about"] as const

export type SettingsSectionId = (typeof SETTINGS_SECTION_IDS)[number]

export function isSettingsSectionId(v: string | undefined): v is SettingsSectionId {
  return (SETTINGS_SECTION_IDS as readonly string[]).includes(v ?? "")
}
