import { describe, expect, it } from "vitest"
import { inkOn, liftForDark, luminance, mix, parseColor } from "./colour"

describe("colour maths", () => {
  it("parses hex, rgb and hsl, and rejects gradients", () => {
    expect(parseColor("#123456")).toEqual([18, 52, 86])
    expect(parseColor("#fff")).toEqual([255, 255, 255])
    expect(parseColor("rgb(10, 20, 30)")).toEqual([10, 20, 30])
    expect(parseColor("hsl(0, 100%, 50%)")).toEqual([255, 0, 0])
    expect(parseColor("linear-gradient(red, blue)")).toBeNull()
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
    expect(inkOn("linear-gradient(red, blue)", "dark", "light")).toBeNull()
  })

  it("reads CSS named colours and lifts a dark one for the dark ground", () => {
    expect(parseColor("Blue")).toEqual([0, 0, 255])
    expect(parseColor("rebeccapurple")).toEqual([102, 51, 153])
    const lifted = liftForDark("blue")
    expect(lifted).toMatch(/^#[0-9a-f]{6}$/)
    expect(lifted).not.toBe("blue")
    expect(luminance(parseColor(lifted)!)).toBeGreaterThanOrEqual(0.2)
    expect(liftForDark("white")).toBe("white")
  })
})

describe("mix", () => {
  it("blends a toward b and leaves a alone when either is unparseable", () => {
    expect(mix("#000000", "#ffffff", 0)).toBe("#000000")
    expect(mix("#000000", "#ffffff", 1)).toBe("#ffffff")
    expect(mix("#ff0000", "#0000ff", 0.5)).toBe("#800080")
    expect(mix("#123456", "linear-gradient(red, blue)", 0.5)).toBe("#123456")
  })
})
