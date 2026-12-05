/** The Settings dialog's section ids, outside the feature so the dialog store can import them. */
export const SETTINGS_SECTION_IDS = [
  "general",
  "instance",
  "assistant-model",
  "account",
  "usage",
  "about",
] as const

export type SettingsSectionId = (typeof SETTINGS_SECTION_IDS)[number]
