import { describe, expect, it } from "vitest"
import { fileStem } from "./file-stem"

describe("fileStem", () => {
  it("strips exactly one network suffix, whatever its case", () => {
    expect(fileStem("/home/ada/base_s_50_2030.nc")).toBe("base_s_50_2030")
    expect(fileStem("/home/ada/grid.H5")).toBe("grid")
    expect(fileStem("C:\\nets\\grid.xlsx")).toBe("grid")
  })

  it("keeps dots that are part of the name", () => {
    expect(fileStem("/home/ada/network.v2.nc")).toBe("network.v2")
    expect(fileStem("/home/ada/lv1.25.nc")).toBe("lv1.25")
  })
})
