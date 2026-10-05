/** The favicon's shapes, in its 450 x 450 viewBox. */

type Dot = { cx: number; cy: number; fill: string }

/** The three bars. */
const BARS = [
  "M219.38,142.49l-111.54,189.62c-9.84-13.92-25.63-23.35-43.67-24.59l112.02-190.44c9.59,14.13,25.22,23.83,43.18,25.41h0Z",
  "M384.71,307.11c-13.19,1.17-26.04,6.79-36.14,16.89-2.66,2.66-5.01,5.51-7.04,8.51l-111.78-190.02c17.96-1.57,33.59-11.28,43.18-25.41l111.77,190.03h0Z",
  "M337.08,390.37H113.16c3.47-7.46,5.39-15.77,5.39-24.54s-2.11-17.83-5.87-25.56h224.38c-7.5,15.81-7.5,34.29,0,50.1h0Z",
]

/** The three dots, clockwise from the top. */
const DOTS: Dot[] = [
  { cx: 224.57, cy: 84.27, fill: "#ffbf00" },
  { cx: 389.89, cy: 365.33, fill: "#2993b5" },
  { cx: 60.11, cy: 365.33, fill: "#0a8754" },
]
const DOT_R = 50.1

/** The dots' centroid as a CSS transform-origin, in % of the logo box. */
const CENTROID_ORIGIN = (() => {
  const mean = (k: "cx" | "cy") => DOTS.reduce((sum, dot) => sum + dot[k], 0) / DOTS.length
  return `${(mean("cx") / 450) * 100}% ${(mean("cy") / 450) * 100}%`
})()

export { BARS, CENTROID_ORIGIN, DOTS, DOT_R }
export type { Dot }
