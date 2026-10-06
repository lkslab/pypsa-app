/**
 * The Settings dialog's section ids, kept out of the feature so the dialog
 * store and the `/settings/:section` deep link can name a section without a
 * deep import into features/settings.
 */
export const SETTINGS_SECTION_IDS = ["general", "assistant-model", "account", "about"] as const

export type SettingsSectionId = (typeof SETTINGS_SECTION_IDS)[number]

export function isSettingsSectionId(v: string | undefined): v is SettingsSectionId {
  return (SETTINGS_SECTION_IDS as readonly string[]).includes(v ?? "")
}
