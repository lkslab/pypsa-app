import { describe, expect, it } from "vitest"
import type { ChartRenderResponse } from "@/lib/api/types"
import { hashColor } from "@/lib/registry/carriers"
import { CARRIER_TOKENS, chartTheme } from "@/lib/registry/chart-tokens"
import { liftForDark } from "@/lib/registry/colour"
import { chartStyle } from "./style"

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

describe("chartStyle", () => {
  it.each([false, true])(
    "colours carriers from the tokens, lifted for dark (dark: %s)",
    (isDark) => {
      const style = chartStyle(payload(), isDark)
      const lift = isDark ? liftForDark : (c: string) => c
      expect(style.colorFor("onwind", "carrier")).toBe(lift(CARRIER_TOKENS.onwind.color))
      expect(style.colorFor("solar", "bus_carrier")).toBe(lift(CARRIER_TOKENS.solar.color))
      expect(style.theme).toEqual(chartTheme(isDark))
    },
  )

  it("colours networks from the palette in network order, and names them", () => {
    const style = chartStyle(payload(), true)
    const palette = chartTheme(true).categorical
    expect(palette.length).toBeGreaterThanOrEqual(12)
    expect(style.colorFor(NET_B, "network")).toBe(palette[1])
    expect(style.colorFor(NET_A, "network")).toBe(palette[0])
    expect(style.nameFor(NET_A, "network")).toBe("Base case")
    expect(style.nameFor(NET_B, "network")).toBe("Net zero")
    expect(style.nameFor("elsewhere", "network")).toBe("elsewhere")
  })

  it("gives any other dimension its first-seen slot, and total the first colour", () => {
    const style = chartStyle(payload(), false)
    const palette = chartTheme(false).categorical
    expect(style.colorFor("Bremen Converter", "member")).toBe(palette[0])
    expect(style.colorFor("DC link", "member")).toBe(palette[1])
    expect(style.colorFor("Bremen Converter", "member")).toBe(palette[0])
    expect(style.colorFor("2030", "period")).toBe(palette[2])
    expect(style.colorFor("total", "total")).toBe(palette[0])
    expect(style.nameFor("Bremen Converter", "member")).toBe("Bremen Converter")
  })

  it("prefers the record to the token, and hashes when neither knows the carrier", () => {
    const style = chartStyle(
      payload({
        solar: { color: "#000000", nice_name: "Sun" },
        mystery: { color: "nan" },
      }),
      false,
    )
    expect(style.colorFor("solar", "carrier")).toBe("#000000")
    expect(style.colorFor("mystery", "carrier")).toBe(hashColor("mystery"))
    expect(style.nameFor("solar", "carrier")).toBe("Sun")
    expect(style.nameFor("mystery", "carrier")).toBe("Mystery")
  })

  it("retries with a trailing -Carrier stripped and drops it from the name", () => {
    const style = chartStyle(payload(), false)
    expect(style.colorFor("solar-Carrier", "carrier")).toBe(CARRIER_TOKENS.solar.color)
    expect(style.nameFor("solar-Carrier", "carrier")).toBe(CARRIER_TOKENS.solar.niceName)
    expect(style.nameFor("foo bar-Carrier", "carrier")).toBe("Foo bar")
  })

  it("lifts very dark carrier colours on the dark ground only", () => {
    const carriers = { "Custom demand": { color: "#0a1a3a" } }
    expect(chartStyle(payload(carriers), false).colorFor("Custom demand", "carrier")).toBe(
      "#0a1a3a",
    )
    expect(chartStyle(payload(carriers), true).colorFor("Custom demand", "carrier")).not.toBe(
      "#0a1a3a",
    )
  })

  it("works without a carriers block", () => {
    const style = chartStyle({ carriers: undefined, networks: [] }, false)
    expect(style.colorFor("onwind", "carrier")).toBe(CARRIER_TOKENS.onwind.color)
  })
})

describe("chartStyle on ordinal members", () => {
  const members = ["a", "b", "c", "d", "e"].map((id) => ({
    id,
    name: id.toUpperCase(),
  }))

  it("steps the network colours along the sequential ramp by member index", () => {
    const theme = chartTheme(false)
    const style = chartStyle({ carriers: {}, networks: members, ordinal: true }, false)
    const colours = members.map((m) => style.colorFor(m.id, "network"))
    expect(colours[0]).toBe(theme.sequential[0])
    expect(colours[4]).toBe(theme.sequential[theme.sequential.length - 1])
    expect(new Set(colours).size).toBe(5)
    expect(colours.every((c) => theme.sequential.includes(c))).toBe(true)
  })

  it("keeps the palette when the members are not ordinal", () => {
    const style = chartStyle({ carriers: {}, networks: members, ordinal: false }, false)
    expect(style.colorFor("b", "network")).toBe(chartTheme(false).categorical[1])
  })

  it.each([false, true])(
    "colours sectors from the theme, else from the slot palette (dark: %s)",
    (isDark) => {
      const theme = chartTheme(isDark)
      const style = chartStyle({ carriers: {}, networks: members }, isDark)
      expect(style.colorFor("Heat", "sector")).toBe(theme.sectors.Heat)
      expect(style.colorFor("Power", "sector")).toBe(theme.sectors.Power)
      expect(style.colorFor("Mystery", "sector")).toBe(theme.categorical[0])
    },
  )
})
