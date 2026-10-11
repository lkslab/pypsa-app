import { describe, expect, it } from "vitest"
import { inkOn, liftForDark, luminance, parseColor } from "./colour"

describe("colour maths", () => {
  it("parses hex, rgb and hsl, and rejects named colours", () => {
    expect(parseColor("#123456")).toEqual([18, 52, 86])
    expect(parseColor("#fff")).toEqual([255, 255, 255])
    expect(parseColor("rgb(10, 20, 30)")).toEqual([10, 20, 30])
    expect(parseColor("hsl(0, 100%, 50%)")).toEqual([255, 0, 0])
    expect(parseColor("dodgerblue")).toBeNull()
  })

  it("lifts only dark colours, keeping the hue, deterministically", () => {
    const navy = liftForDark("#123456")
    expect(navy).toBe(liftForDark("#123456"))
    expect(luminance(parseColor(navy)!)).toBeGreaterThan(luminance(parseColor("#123456")!) * 2)
    expect(liftForDark("#3987e5")).toBe("#3987e5")
    expect(liftForDark("dodgerblue")).toBe("dodgerblue")
  })

  it("lifts a saturated pure blue and keeps it apart from a lifted navy", () => {
    const navy = parseColor(liftForDark("#110D63"))!
    const blue = parseColor(liftForDark("#0000FF"))!
    expect(luminance(blue)).toBeGreaterThan(0.2)
    expect(luminance(navy)).toBeGreaterThan(0.2)
    // the darker input is lifted further, and the two stay visibly different
    expect(luminance(navy) / luminance(parseColor("#110D63")!)).toBeGreaterThan(
      luminance(blue) / luminance(parseColor("#0000FF")!),
    )
    expect(Math.hypot(navy[0] - blue[0], navy[1] - blue[1], navy[2] - blue[2])).toBeGreaterThan(40)
  })

  it("picks dark ink on light fills and light ink on dark ones", () => {
    expect(inkOn("#f5e6a0", "dark", "light")).toBe("dark")
    expect(inkOn("#184f95", "dark", "light")).toBe("light")
    expect(inkOn("tomato", "dark", "light")).toBeNull()
  })
})
