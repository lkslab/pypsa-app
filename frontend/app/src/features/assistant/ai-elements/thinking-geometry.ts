/**
 * Geometry of the reply logo rolling up stairs, in px of the 20 px logo box.
 * The triangle only turns about its centroid, the stairs orbit it at radius
 * `R` and shift one stair down-left per completed step.
 */

type Point = [number, number]

const SCALE = 20 / 450
/** Dot centres of the favicon, top, left, right. */
const MEASURED: Point[] = [
  [224.57 * SCALE, 84.27 * SCALE],
  [60.11 * SCALE, 365.33 * SCALE],
  [389.89 * SCALE, 365.33 * SCALE],
]

// Equilateral on the measured base, within 0.25 px of the favicon, so a landing matches rest exactly.
const [, LEFT, RIGHT] = MEASURED
const SIDE = RIGHT[0] - LEFT[0]
const R = SIDE / Math.sqrt(3)
const CENTROID: Point = [(LEFT[0] + RIGHT[0]) / 2, LEFT[1] - R / 2]
const RUN = 1.5 * R
const RISE = RUN * Math.tan(Math.PI / 6)

/** Far enough past the window that path ends stay out of sight. */
const FAR = 200

/** Corner directions from the centroid at rest, deg clockwise from +x, top, left, right. */
const CORNER_ANGLES = [270, 150, 30]

const GEOMETRY = {
  corners: MEASURED,
  centroid: CENTROID,
  R,
  run: RUN,
  rise: RISE,
} as const

const dir = (deg: number): Point => [
  Math.cos((deg * Math.PI) / 180),
  Math.sin((deg * Math.PI) / 180),
]

/** Corners of the triangle rotated by `alphaDeg` about the centroid. */
function cornersAt(alphaDeg: number): Point[] {
  return CORNER_ANGLES.map((a) => {
    const [dx, dy] = dir(a + alphaDeg)
    return [CENTROID[0] + R * dx, CENTROID[1] + R * dy]
  })
}

/** The stairs' translation at orbit angle `thetaDeg` after `step` completed steps. */
function stairsShift(thetaDeg: number, step: number): Point {
  const [dx, dy] = dir(thetaDeg)
  return [R * dx - step * RUN, R * dy + step * RISE]
}

/** Nose `j` in the stairs' own frame. Nose 0 sits on the bottom floor. */
function noseAt(j: number): Point {
  return [CENTROID[0] + j * RUN, CENTROID[1] - j * RISE]
}

/**
 * The three corners in the stairs' frame, triangle at `alphaDeg`, stairs at
 * orbit `thetaDeg` after `step` steps.
 */
function cornerAt(alphaDeg: number, thetaDeg: number, step: number): Point[] {
  const [sx, sy] = stairsShift(thetaDeg, step)
  return cornersAt(alphaDeg).map(([x, y]) => [x - sx, y - sy])
}

/**
 * Outline of the stairs from nose `from` to nose `to`, filled below. With
 * `top`, nose `to` opens onto a flat landing instead of further stairs.
 */
function stairsPath(from: number, to: number, top: boolean): string {
  const far = FAR
  const [x0, y0] = noseAt(from)
  let d = from === 0 ? `M${x0 - far},${y0}` : `M${x0},${y0 + far}V${y0}`
  for (let j = from + 1; j <= to; j++) {
    const [x, y] = noseAt(j)
    d += `H${x}V${y}`
  }
  const [xe, ye] = noseAt(to)
  d += top ? `H${xe + far}` : `H${xe + RUN}V${ye - far}`
  return `${d}V${ye + far * 2}H${x0 - far}Z`
}

/** The treads and risers alone from the nose below `from` to past nose `to`, open, for a stroke.
 * Starting a nose early redraws the riser the overlay's fill half covers. */
function stairsLine(from: number, to: number): string {
  const start = Math.max(0, from - 1)
  const [x0, y0] = noseAt(start)
  let d = start === 0 ? `M${x0 - FAR},${y0}H${x0}` : `M${x0},${y0}`
  for (let j = start + 1; j <= to; j++) {
    const [x, y] = noseAt(j)
    d += `H${x}V${y}`
  }
  const [xe, ye] = noseAt(to)
  return `${d}H${xe + RUN}V${ye - FAR}`
}

export { GEOMETRY, cornerAt, cornersAt, noseAt, stairsLine, stairsPath }
export type { Point }
