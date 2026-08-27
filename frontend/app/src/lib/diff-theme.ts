/**
 * Shared @pierre/diffs rendering options. Two bundled Shiki themes, one per app
 * scheme, so a snapshot reads in both light and dark.
 */
export const DIFF_THEME = { light: "github-light", dark: "github-dark" } as const

/** The theme options a diff or file view passes to @pierre/diffs, per app scheme. */
export function diffOptions(isDark: boolean) {
  return { theme: DIFF_THEME, themeType: isDark ? ("dark" as const) : ("light" as const) }
}
