/**
 * What every chart gets before its own option: a transparent background so
 * the card's theme shows through, and the app's font rather than ECharts'
 * own sans-serif stack. Plain module (no React) so the headless gallery
 * renderer applies the same defaults.
 */
export const HOUSE_DEFAULTS = {
  backgroundColor: "transparent",
  textStyle: { fontFamily: "inherit" },
} as const
