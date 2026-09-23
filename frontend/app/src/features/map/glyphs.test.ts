import { describe, expect, it } from "vitest"
import {
  MAX_ARROW_PX,
  MAX_RADIUS_PX,
  arrowHead,
  arrowPolygon,
  branchWidth,
  degPerPx,
  halfWedgeAngles,
  ladderFloor,
  legendReferences,
  maxVisibleTotal,
  radiusFor,
  wedgeAngles,
  wedgePolygon,
} from "./glyphs"

describe("degPerPx", () => {
  it("shrinks y as latitude grows, x stays fixed for a given zoom", () => {
    const equator = degPerPx(5, 0)
    const midLat = degPerPx(5, 60)
    expect(midLat.x).toBeCloseTo(equator.x)
    expect(midLat.y).toBeLessThan(equator.y)
  })

  it("follows the web mercator 512px tile formula", () => {
    const dpp = degPerPx(0, 0)
    expect(dpp.x).toBeCloseTo(360 / 512)
    expect(dpp.y).toBeCloseTo(360 / 512)
  })

  it("halves x for each zoom level (2**zoom in the denominator)", () => {
    const z0 = degPerPx(0, 0)
    const z1 = degPerPx(1, 0)
    const z2 = degPerPx(2, 0)
    expect(z1.x).toBeCloseTo(z0.x / 2)
    expect(z2.x).toBeCloseTo(z0.x / 4)
  })

  it("scales y by exactly cos(latitude in radians)", () => {
    const flat = degPerPx(5, 0)
    const tilted = degPerPx(5, 60)
    expect(tilted.y).toBeCloseTo(flat.x * Math.cos((60 * Math.PI) / 180))
  })
})

describe("wedgeAngles", () => {
  it("spans the full circle proportional to value, in input order", () => {
    const wedges = wedgeAngles([
      { carrier: "AC", value: 1 },
      { carrier: "DC", value: 3 },
    ])
    expect(wedges[0]).toMatchObject({ start: 0, end: Math.PI / 2 })
    expect(wedges[1].start).toBeCloseTo(Math.PI / 2)
    expect(wedges[1].end).toBeCloseTo(2 * Math.PI)
  })

  it("shares the boundary angle between adjacent wedges", () => {
    const wedges = wedgeAngles([
      { carrier: "AC", value: 2 },
      { carrier: "DC", value: 2 },
      { carrier: "gas", value: 4 },
    ])
    expect(wedges[1].start).toBeCloseTo(wedges[0].end)
    expect(wedges[2].start).toBeCloseTo(wedges[1].end)
  })

  it("degenerates to zero-width wedges when the total is zero", () => {
    const wedges = wedgeAngles([{ carrier: "AC", value: 0 }])
    expect(wedges[0].start).toBe(0)
    expect(wedges[0].end).toBe(0)
  })
})

describe("wedgePolygon", () => {
  const dpp = { x: 1, y: 1 }

  it("lands a quarter wedge's end vertex west of center, going CCW", () => {
    const poly = wedgePolygon([0, 0], 10, 0, Math.PI / 2, dpp)
    const end = poly[poly.length - 2]
    expect(end[0]).toBeCloseTo(-10)
    expect(end[1]).toBeCloseTo(0)
  })

  it("closes center-arc-center", () => {
    const poly = wedgePolygon([5, 5], 10, 0, Math.PI / 2, dpp)
    expect(poly[0]).toEqual([5, 5])
    expect(poly[poly.length - 1]).toEqual([5, 5])
  })

  it("samples ceil(5 * |span|) + 1 arc points between the two center points", () => {
    const span = Math.PI / 2
    const poly = wedgePolygon([0, 0], 10, 0, span, dpp)
    const expectedArcPoints = Math.ceil(5 * span) + 1
    // A quarter turn: ceil(5 * PI/2) + 1 = ceil(7.85) + 1 = 9 arc points, plus
    // the center at each end.
    expect(expectedArcPoints).toBe(9)
    expect(poly.length).toBe(11)
  })

  it("scales x and y by their own dpp component, not a shared one", () => {
    const anisotropic = { x: 2, y: 3 }
    const poly = wedgePolygon([0, 0], 10, 0, Math.PI / 2, anisotropic)
    const start = poly[1]! // t = 0: x = -10*sin(0)*2 = 0, y = 10*cos(0)*3 = 30
    const end = poly[poly.length - 2]! // t = PI/2: x = -10*sin(PI/2)*2 = -20, y = 10*cos(PI/2)*3 = 0
    expect(start[0]).toBeCloseTo(0)
    expect(start[1]).toBeCloseTo(30)
    expect(end[0]).toBeCloseTo(-20)
    expect(end[1]).toBeCloseTo(0)
  })
})

describe("halfWedgeAngles", () => {
  const dpp = { x: 1, y: 1 }

  it("upper half spans -pi/2 to +pi/2, end vertex of a full half lands west of centre", () => {
    const wedges = halfWedgeAngles([{ carrier: "wind", value: 1 }], "upper")
    expect(wedges[0].start).toBeCloseTo(-Math.PI / 2)
    expect(wedges[0].end).toBeCloseTo(Math.PI / 2)
    const poly = wedgePolygon([0, 0], 10, wedges[0].start, wedges[0].end, dpp)
    const end = poly[poly.length - 2]
    expect(end[0]).toBeCloseTo(-10)
    expect(end[1]).toBeCloseTo(0)
  })

  it("lower half spans -pi/2 down to -3pi/2, decreasing, arc runs east then west below centre", () => {
    const wedges = halfWedgeAngles([{ carrier: "wind", value: 1 }], "lower")
    expect(wedges[0].start).toBeCloseTo(-Math.PI / 2)
    expect(wedges[0].end).toBeCloseTo((-3 * Math.PI) / 2)
    // start > end: wedgePolygon must sample the arc clockwise (east -> south -> west).
    const poly = wedgePolygon([0, 0], 10, wedges[0].start, wedges[0].end, dpp)
    const first = poly[1]
    const last = poly[poly.length - 2]
    expect(first[0]).toBeCloseTo(10) // east (3 o'clock)
    expect(first[1]).toBeCloseTo(0)
    expect(last[0]).toBeCloseTo(-10) // west (9 o'clock), reached via south
    expect(last[1]).toBeCloseTo(0)
  })

  it("two upper wedges share their boundary angle, in input order", () => {
    const wedges = halfWedgeAngles(
      [
        { carrier: "wind", value: 1 },
        { carrier: "solar", value: 1 },
      ],
      "upper",
    )
    expect(wedges[1].start).toBeCloseTo(wedges[0].end)
    expect(wedges[0].start).toBeCloseTo(-Math.PI / 2)
    expect(wedges[1].end).toBeCloseTo(Math.PI / 2)
  })

  it("degenerates to zero-width wedges when the half's total is zero", () => {
    const wedges = halfWedgeAngles([{ carrier: "wind", value: 0 }], "upper")
    expect(wedges[0].start).toBeCloseTo(-Math.PI / 2)
    expect(wedges[0].end).toBeCloseTo(-Math.PI / 2)
  })
})

describe("radiusFor", () => {
  it("is area-true: radius doubles (area quadruples) when the value quadruples", () => {
    const base = radiusFor(10, 100, MAX_RADIUS_PX)
    const quadrupled = radiusFor(40, 100, MAX_RADIUS_PX)
    expect(quadrupled).toBeCloseTo(2 * base)
  })

  it("is 0 when total is 0", () => {
    expect(radiusFor(0, 100, MAX_RADIUS_PX)).toBe(0)
  })

  it("is 0 when maxTotal is 0", () => {
    expect(radiusFor(10, 0, MAX_RADIUS_PX)).toBe(0)
  })
})

describe("maxVisibleTotal", () => {
  const glyphs = [
    { x: 0, y: 0, total: 5 },
    { x: 10, y: 10, total: 50 },
    { x: 100, y: 100, total: 500 },
  ]

  it("takes the largest total among glyphs inside bounds", () => {
    const bounds: [[number, number], [number, number]] = [
      [-1, -1],
      [20, 20],
    ]
    expect(maxVisibleTotal(glyphs, bounds)).toBe(50)
  })

  it("falls back to the global max when bounds is null", () => {
    expect(maxVisibleTotal(glyphs, null)).toBe(500)
  })

  it("falls back to the global max when nothing is inside bounds", () => {
    const bounds: [[number, number], [number, number]] = [
      [1000, 1000],
      [2000, 2000],
    ]
    expect(maxVisibleTotal(glyphs, bounds)).toBe(500)
  })

  it("is 0 for an empty glyph list", () => {
    expect(maxVisibleTotal([], null)).toBe(0)
  })
})

describe("branchWidth", () => {
  it("follows sqrt scaling", () => {
    const quarter = branchWidth(25, 100, 8)
    expect(quarter).toBeCloseTo(4)
  })

  it("never goes below 1px", () => {
    expect(branchWidth(0, 100, 8)).toBe(1)
  })

  it("is exactly 1px when value is null", () => {
    expect(branchWidth(null, 100, 8)).toBe(1)
  })

  it("is 1px when maxValue is 0", () => {
    expect(branchWidth(10, 0, 8)).toBe(1)
  })
})

describe("MAX_ARROW_PX", () => {
  it("is 24", () => {
    expect(MAX_ARROW_PX).toBe(24)
  })
})

describe("arrowHead", () => {
  it("follows sqrt scaling", () => {
    expect(arrowHead(25, 100, MAX_ARROW_PX)).toBeCloseTo(MAX_ARROW_PX / 2)
  })

  it("is 0 for a null value", () => {
    expect(arrowHead(null, 100, MAX_ARROW_PX)).toBe(0)
  })

  it("is 0 for a zero value", () => {
    expect(arrowHead(0, 100, MAX_ARROW_PX)).toBe(0)
  })

  it("is 0 for a non-positive max", () => {
    expect(arrowHead(10, 0, MAX_ARROW_PX)).toBe(0)
    expect(arrowHead(10, -5, MAX_ARROW_PX)).toBe(0)
  })

  it("scales by the absolute value, so a negative flow still produces a head", () => {
    expect(arrowHead(-25, 100, MAX_ARROW_PX)).toBeCloseTo(MAX_ARROW_PX / 2)
  })
})

describe("arrowPolygon", () => {
  const dpp = { x: 1, y: 1 }

  it("returns an empty polygon when headPx is 0", () => {
    expect(arrowPolygon([0, 0], [10, 0], 0, dpp)).toEqual([])
  })

  it("places the tip beyond the midpoint toward `to`", () => {
    const poly = arrowPolygon([0, 0], [10, 0], 4, dpp)
    const tip = poly[0]!
    // midpoint (5,0) + dir(1,0) * headPx/2(2) = (7,0)
    expect(tip[0]).toBeCloseTo(7)
    expect(tip[1]).toBeCloseTo(0)
  })

  it("bases sit perpendicular to the direction, straddling the point behind the midpoint", () => {
    const poly = arrowPolygon([0, 0], [10, 0], 4, dpp)
    const [base1, base2] = [poly[1]!, poly[2]!]
    // midpoint (5,0) - dir(1,0) * headPx/2(2) = (3,0), then +/- perp(0,1) * headPx/2(2)
    expect(base1[0]).toBeCloseTo(3)
    expect(base2[0]).toBeCloseTo(3)
    expect([base1[1], base2[1]].sort((a, b) => a - b)).toEqual([-2, 2])
  })

  it("scales x and y through their own dpp component", () => {
    // dpp.x=2 halves the pixel distance along x (5px, not 10), dpp.y=5 turns
    // the 2px perpendicular offset into 10 degrees of latitude.
    const anisotropic = { x: 2, y: 5 }
    const poly = arrowPolygon([0, 0], [10, 0], 4, anisotropic)
    const [tip, base1, base2] = [poly[0]!, poly[1]!, poly[2]!]
    expect(tip[0]).toBeCloseTo(9)
    expect(tip[1]).toBeCloseTo(0)
    expect(base1[0]).toBeCloseTo(1)
    expect(base2[0]).toBeCloseTo(1)
    expect([base1[1], base2[1]].sort((a, b) => a - b)).toEqual([-10, 10])
  })
})

describe("ladderFloor", () => {
  it.each([
    [1, 1],
    [1.9, 1],
    [2, 2],
    [4.9, 2],
    [5, 5],
    [9.9, 5],
    [10, 10],
    [15, 10],
    [0.7, 0.5],
    [0.3, 0.2],
    [999, 500],
    [2500, 2000],
  ])("floors %s to the ladder value %s", (input, expected) => {
    expect(ladderFloor(input)).toBeCloseTo(expected)
  })
})

describe("legendReferences", () => {
  it("returns two deduplicated circles and a line", () => {
    const refs = legendReferences(1000, 100, 36, 8)
    expect(refs.circles.map((c) => c.value)).toEqual([1000, 200])
    expect(refs.circles[0].radiusPx).toBeCloseTo(36)
    expect(refs.line).not.toBeNull()
    expect(refs.line?.value).toBe(100)
  })

  it("is null for the line when maxBranchValue is 0", () => {
    const refs = legendReferences(1000, 0, 36, 8)
    expect(refs.line).toBeNull()
  })

  it("emits no circles when maxBusTotal is 0 (no zero-value, zero-radius circle)", () => {
    const refs = legendReferences(0, 100, 36, 8)
    expect(refs.circles).toEqual([])
  })

  it("emits no circles when maxBusTotal is negative (all-negative visible carriers)", () => {
    const refs = legendReferences(-5, 100, 36, 8)
    expect(refs.circles).toEqual([])
  })
})
