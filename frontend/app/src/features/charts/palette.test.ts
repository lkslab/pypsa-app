import { describe, expect, it } from "vitest"
import type { ChartRenderResponse } from "@/lib/api/types"
import { hashColor } from "@/lib/registry/carriers"
import { CARRIER_TOKENS, chartTheme } from "@/lib/registry/chart-tokens"
import { liftForDark } from "@/lib/registry/colour"
import { chartPalette } from "./palette"

const NET_A = "results/networks/base.record"
const NET_B = "results/networks/net-zero.record"

function payload(
  carriers: ChartRenderResponse["carriers"] = {},
): Pick<ChartRenderResponse, "carriers" | "networks"> {
  return {
    carriers,
    networks: [
      { id: NET_A, name: "Base case" },
      { id: NET_B, name: "Net zero" },
    ],
  }
}

describe("chartPalette", () => {
  it.each([false, true])(
    "colours carriers from the tokens, lifted for dark (dark: %s)",
    (isDark) => {
      const palette = chartPalette(payload(), isDark)
      const lift = isDark ? liftForDark : (c: string) => c
      expect(palette.colorFor("onwind", "carrier")).toBe(lift(CARRIER_TOKENS.onwind.color))
      expect(palette.colorFor("solar", "bus_carrier")).toBe(lift(CARRIER_TOKENS.solar.color))
      expect(palette.theme).toEqual(chartTheme(isDark))
    },
  )

  it("colours networks from the palette in network order, and names them", () => {
    const palette = chartPalette(payload(), true)
    const categorical = chartTheme(true).categorical
    expect(categorical.length).toBeGreaterThanOrEqual(12)
    expect(palette.colorFor(NET_B, "network")).toBe(categorical[1])
    expect(palette.colorFor(NET_A, "network")).toBe(categorical[0])
    expect(palette.nameFor(NET_A, "network")).toBe("Base case")
    expect(palette.nameFor(NET_B, "network")).toBe("Net zero")
    expect(palette.nameFor("elsewhere", "network")).toBe("elsewhere")
  })

  it("gives any other dimension its first-seen slot, and total the first colour", () => {
    const palette = chartPalette(payload(), false)
    const categorical = chartTheme(false).categorical
    expect(palette.colorFor("Bremen Converter", "member")).toBe(categorical[0])
    expect(palette.colorFor("DC link", "member")).toBe(categorical[1])
    expect(palette.colorFor("Bremen Converter", "member")).toBe(categorical[0])
    expect(palette.colorFor("2030", "period")).toBe(categorical[2])
    expect(palette.colorFor("total", "total")).toBe(categorical[0])
    expect(palette.nameFor("Bremen Converter", "member")).toBe("Bremen Converter")
  })

  it("prefers the record to the token, and hashes when neither knows the carrier", () => {
    const palette = chartPalette(
      payload({
        solar: { color: "#000000", nice_name: "Sun" },
        mystery: { color: "nan" },
      }),
      false,
    )
    expect(palette.colorFor("solar", "carrier")).toBe("#000000")
    expect(palette.colorFor("mystery", "carrier")).toBe(hashColor("mystery"))
    expect(palette.nameFor("solar", "carrier")).toBe("Sun")
    expect(palette.nameFor("mystery", "carrier")).toBe("Mystery")
  })

  it("retries with a trailing -Carrier stripped and drops it from the name", () => {
    const palette = chartPalette(payload(), false)
    expect(palette.colorFor("solar-Carrier", "carrier")).toBe(CARRIER_TOKENS.solar.color)
    expect(palette.nameFor("solar-Carrier", "carrier")).toBe(CARRIER_TOKENS.solar.niceName)
    expect(palette.nameFor("foo bar-Carrier", "carrier")).toBe("Foo bar")
  })

  it("lifts very dark carrier colours on the dark ground only", () => {
    const carriers = { "Custom demand": { color: "#0a1a3a" } }
    expect(chartPalette(payload(carriers), false).colorFor("Custom demand", "carrier")).toBe(
      "#0a1a3a",
    )
    expect(chartPalette(payload(carriers), true).colorFor("Custom demand", "carrier")).not.toBe(
      "#0a1a3a",
    )
  })

  it("works without a carriers block", () => {
    const palette = chartPalette({ carriers: undefined, networks: [] }, false)
    expect(palette.colorFor("onwind", "carrier")).toBe(CARRIER_TOKENS.onwind.color)
  })
})

describe("chartPalette on ordinal members", () => {
  const members = ["a", "b", "c", "d", "e"].map((id) => ({
    id,
    name: id.toUpperCase(),
  }))

  it("steps the network colours along the sequential ramp by member index", () => {
    const theme = chartTheme(false)
    const palette = chartPalette({ carriers: {}, networks: members, ordinal: true }, false)
    const colours = members.map((m) => palette.colorFor(m.id, "network"))
    expect(colours[0]).toBe(theme.sequential[0])
    expect(colours[4]).toBe(theme.sequential[theme.sequential.length - 1])
    expect(new Set(colours).size).toBe(5)
    expect(colours.every((c) => theme.sequential.includes(c))).toBe(true)
  })

  it("keeps the palette when the members are not ordinal", () => {
    const palette = chartPalette({ carriers: {}, networks: members, ordinal: false }, false)
    expect(palette.colorFor("b", "network")).toBe(chartTheme(false).categorical[1])
  })

  it.each([false, true])(
    "colours sectors from the theme, else from the slot palette (dark: %s)",
    (isDark) => {
      const theme = chartTheme(isDark)
      const palette = chartPalette({ carriers: {}, networks: members }, isDark)
      expect(palette.colorFor("Heat", "sector")).toBe(theme.sectors.Heat)
      expect(palette.colorFor("Power", "sector")).toBe(theme.sectors.Power)
      expect(palette.colorFor("Mystery", "sector")).toBe(theme.categorical[0])
    },
  )
})
