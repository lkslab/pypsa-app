/**
 * The Size/Width/Flow chips and the More popover: pure props in, so plain
 * render tests suffice - no query harness needed (same seam as picker.tsx).
 */
import { render, screen, waitFor } from "@testing-library/react"
import { useEffect } from "react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { MapSourcesResponse, SourceEntry } from "@/lib/api/types"
import { TabProvider } from "@/workspace"
import { useTabStore, type TabEntry } from "@/workspace"
import { resolveChannel, type Channel, type ChannelResolution } from "./model"
import { EncodingChips, MoreEditor, type EncodingProps } from "./editor"
import { useEncoding } from "./use-encoding"

/** A catalog entry; pass `component` for an attribute entry, omit it for a statistic. */
function entry(
  overrides: Partial<SourceEntry> & { name: string },
  component?: string,
): SourceEntry {
  const merged = {
    unit: null,
    dtype: "numeric" as const,
    signed: false,
    time_varying: false,
    location: "statistic" as const,
    aggregation: null,
    default: null,
    label: null,
    description: null,
    ...overrides,
  }
  return component === undefined
    ? { kind: "statistic", ref: `s:${merged.name}`, ...merged }
    : { kind: "attribute", ref: `a:${component}.${merged.name}`, ...merged }
}

const SOURCES: MapSourcesResponse = {
  statistics: {
    bus: [entry({ name: "optimal_capacity", label: "Optimal capacity" })],
    branch: [entry({ name: "transmission", time_varying: true })],
  },
  attributes: {
    Bus: [entry({ name: "v_nom" }, "Bus")],
    Line: [entry({ name: "s_nom" }, "Line")],
  },
}

const OFF: Record<Channel, ChannelResolution> = {
  size: { state: "off" },
  buscolor: { state: "off" },
  width: { state: "off" },
  branchcolor: { state: "off" },
  flow: { state: "off" },
}

const FLOW_ON = { flowAvailable: true, flowOn: true, onFlow: vi.fn() }

function moreProps(overrides: Partial<EncodingProps> = {}): EncodingProps {
  return {
    sources: SOURCES,
    resolutions: OFF,
    onChannel: vi.fn(),
    ...FLOW_ON,
    pie: true,
    onPie: vi.fn(),
    split: false,
    onSplit: vi.fn(),
    scale: 1,
    onScale: vi.fn(),
    busColormap: "viridis",
    onBusColormap: vi.fn(),
    branchColormap: "viridis",
    onBranchColormap: vi.fn(),
    ...overrides,
  }
}

async function openMore() {
  await userEvent.click(screen.getByRole("button", { name: /More/ }))
}

describe("EncodingChips", () => {
  it("shows a channel's resolved label on its chip, joined with an en dash", () => {
    const res = resolveChannel(SOURCES, "size", "s:optimal_capacity")
    render(
      <EncodingChips
        {...FLOW_ON}
        sources={SOURCES}
        resolutions={{ ...OFF, size: res }}
        onChannel={vi.fn()}
      />,
    )
    const chip = screen.getByRole("button", { name: /Size.*Optimal capacity/ })
    // An en dash, not a hyphen.
    expect(chip.textContent).toBe("Size – Optimal capacity")
  })

  it("shows an unlabeled chip when the channel is off", () => {
    render(<EncodingChips {...FLOW_ON} sources={SOURCES} resolutions={OFF} onChannel={vi.fn()} />)
    const chip = screen.getByRole("button", { name: "Size" })
    expect(chip.textContent).toBe("Size")
  })

  it("picking a source from a chip's picker calls onChannel with the parsed ref and closes the chip popover", async () => {
    const onChannel = vi.fn()
    render(<EncodingChips {...FLOW_ON} sources={SOURCES} resolutions={OFF} onChannel={onChannel} />)

    await userEvent.click(screen.getByRole("button", { name: "Size" }))
    await userEvent.click(await screen.findByRole("option", { name: /v_nom/ }))

    expect(onChannel).toHaveBeenCalledWith("size", {
      kind: "attribute",
      component: "Bus",
      name: "v_nom",
    })
    await waitFor(() => expect(screen.queryByRole("listbox")).not.toBeInTheDocument())
  })

  it("renders the Flow toggle pressed when flow is on, with no picker behind it", async () => {
    const onFlow = vi.fn()
    render(
      <EncodingChips
        {...FLOW_ON}
        onFlow={onFlow}
        sources={SOURCES}
        resolutions={OFF}
        onChannel={vi.fn()}
      />,
    )
    const toggle = screen.getByRole("button", { name: "Flow" })
    expect(toggle).toHaveAttribute("aria-pressed", "true")
    await userEvent.click(toggle)
    expect(onFlow.mock.calls[0]?.[0]).toBe(false)
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument()
  })

  it("hides the Flow toggle when the network has no flows", () => {
    render(
      <EncodingChips
        {...FLOW_ON}
        flowAvailable={false}
        sources={SOURCES}
        resolutions={OFF}
        onChannel={vi.fn()}
      />,
    )
    expect(screen.queryByRole("button", { name: "Flow" })).not.toBeInTheDocument()
  })

  it("renders the Size, Width and Flow chips only", () => {
    render(<EncodingChips {...FLOW_ON} sources={SOURCES} resolutions={OFF} onChannel={vi.fn()} />)
    expect(screen.getByRole("button", { name: "Size" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Width" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Flow" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /color/i })).not.toBeInTheDocument()
  })
})

describe("MoreEditor", () => {
  it("the popover stays mounted after an outside pointer press and after Escape, and unmounts from its X", async () => {
    render(<MoreEditor {...moreProps()} />)
    await openMore()
    expect(screen.getByText("Glyph scale")).toBeInTheDocument()

    await userEvent.click(document.body)
    expect(screen.getByText("Glyph scale")).toBeInTheDocument()

    await userEvent.keyboard("{Escape}")
    expect(screen.getByText("Glyph scale")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Close" }))
    await waitFor(() => expect(screen.queryByText("Glyph scale")).not.toBeInTheDocument())
  })

  it("the trigger itself still closes the popover", async () => {
    render(<MoreEditor {...moreProps()} />)
    await openMore()
    expect(screen.getByText("Glyph scale")).toBeInTheDocument()

    await openMore()
    await waitFor(() => expect(screen.queryByText("Glyph scale")).not.toBeInTheDocument())
  })

  it("disables the pie switch when size resolves to an attribute source", async () => {
    const res = resolveChannel(SOURCES, "size", "a:Bus.v_nom")
    render(<MoreEditor {...moreProps({ resolutions: { ...OFF, size: res } })} />)
    await openMore()
    expect(screen.getByRole("switch", { name: /Per-carrier pies/ })).toHaveAttribute(
      "data-disabled",
    )
  })

  it("enables the pie switch when size resolves to an active statistic", async () => {
    const res = resolveChannel(SOURCES, "size", "s:optimal_capacity")
    render(<MoreEditor {...moreProps({ resolutions: { ...OFF, size: res } })} />)
    await openMore()
    expect(screen.getByRole("switch", { name: /Per-carrier pies/ })).not.toHaveAttribute(
      "data-disabled",
    )
  })

  it("disables the split switch when size resolves to an unsigned source", async () => {
    const res = resolveChannel(SOURCES, "size", "s:optimal_capacity")
    render(<MoreEditor {...moreProps({ resolutions: { ...OFF, size: res } })} />)
    await openMore()
    expect(screen.getByRole("switch", { name: /Split/ })).toHaveAttribute("data-disabled")
  })

  it("enables the split switch when size resolves to a signed source", async () => {
    const signedSources: MapSourcesResponse = {
      ...SOURCES,
      statistics: { ...SOURCES.statistics, bus: [entry({ name: "p", signed: true })] },
    }
    const res = resolveChannel(signedSources, "size", "s:p")
    render(
      <MoreEditor {...moreProps({ sources: signedSources, resolutions: { ...OFF, size: res } })} />,
    )
    await openMore()
    expect(screen.getByRole("switch", { name: /Split/ })).not.toHaveAttribute("data-disabled")
  })

  it("shows a Flow arrows switch instead of a Flow picker", async () => {
    const onFlow = vi.fn()
    render(<MoreEditor {...moreProps({ onFlow })} />)
    await openMore()
    expect(screen.queryByRole("button", { name: /^Flow/ })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole("switch", { name: /Flow arrows/ }))
    expect(onFlow.mock.calls[0]?.[0]).toBe(false)
  })

  it("has no Flow arrows switch when the network has no flows", async () => {
    render(<MoreEditor {...moreProps({ flowAvailable: false })} />)
    await openMore()
    expect(screen.queryByRole("switch", { name: /Flow arrows/ })).not.toBeInTheDocument()
  })

  it("no longer shows a disabled by-value-coloring placeholder", async () => {
    render(<MoreEditor {...moreProps()} />)
    await openMore()
    expect(screen.queryByText(/Arrives with by-value coloring/)).not.toBeInTheDocument()
  })

  it("picking a source for the Bus color row calls onChannel", async () => {
    const onChannel = vi.fn()
    render(<MoreEditor {...moreProps({ onChannel })} />)
    await openMore()
    await userEvent.click(screen.getByRole("button", { name: "Bus color" }))
    await userEvent.click(await screen.findByRole("option", { name: /Optimal capacity/ }))
    expect(onChannel).toHaveBeenCalledWith("buscolor", {
      kind: "statistic",
      name: "optimal_capacity",
    })
  })

  it("picking a source for the Branch color row calls onChannel", async () => {
    const onChannel = vi.fn()
    render(<MoreEditor {...moreProps({ onChannel })} />)
    await openMore()
    await userEvent.click(screen.getByRole("button", { name: "Branch color" }))
    await userEvent.click(await screen.findByRole("option", { name: /transmission/ }))
    expect(onChannel).toHaveBeenCalledWith("branchcolor", {
      kind: "statistic",
      name: "transmission",
    })
  })

  it("shows no colormap select when the bus color channel is off", async () => {
    render(<MoreEditor {...moreProps({ resolutions: OFF })} />)
    await openMore()
    expect(screen.queryByRole("combobox", { name: /colormap/i })).not.toBeInTheDocument()
  })

  it("shows a colormap select once the bus color channel is active, defaulting to its prop", async () => {
    const res = resolveChannel(SOURCES, "buscolor", "s:optimal_capacity")
    render(
      <MoreEditor
        {...moreProps({ resolutions: { ...OFF, buscolor: res }, busColormap: "magma" })}
      />,
    )
    await openMore()
    expect(screen.getByRole("combobox", { name: /bus color colormap/i })).toHaveTextContent("Magma")
  })

  it("picking a bus colormap calls onBusColormap", async () => {
    const onBusColormap = vi.fn()
    const res = resolveChannel(SOURCES, "buscolor", "s:optimal_capacity")
    render(<MoreEditor {...moreProps({ resolutions: { ...OFF, buscolor: res }, onBusColormap })} />)
    await openMore()
    await userEvent.click(screen.getByRole("combobox", { name: /bus color colormap/i }))
    await userEvent.click(await screen.findByRole("option", { name: "Plasma" }))
    expect(onBusColormap).toHaveBeenCalledWith("plasma")
  })

  it("shows a colormap select once the branch color channel is active and picking one calls onBranchColormap", async () => {
    const onBranchColormap = vi.fn()
    const res = resolveChannel(SOURCES, "branchcolor", "s:transmission")
    render(
      <MoreEditor
        {...moreProps({ resolutions: { ...OFF, branchcolor: res }, onBranchColormap })}
      />,
    )
    await openMore()
    await userEvent.click(screen.getByRole("combobox", { name: /branch color colormap/i }))
    await userEvent.click(await screen.findByRole("option", { name: "Inferno" }))
    expect(onBranchColormap).toHaveBeenCalledWith("inferno")
  })

  it("toggling the pie switch calls onPie", async () => {
    const onPie = vi.fn()
    const res = resolveChannel(SOURCES, "size", "s:optimal_capacity")
    render(<MoreEditor {...moreProps({ resolutions: { ...OFF, size: res }, pie: false, onPie })} />)
    await openMore()
    await userEvent.click(screen.getByRole("switch", { name: /Per-carrier pies/ }))
    expect(onPie.mock.calls[0]?.[0]).toBe(true)
  })

  it("shows the x0.25 floor scale without rounding up to x0.3", async () => {
    render(<MoreEditor {...moreProps({ scale: 0.25 })} />)
    await openMore()
    expect(screen.getByText("x0.25")).toBeInTheDocument()
  })

  it("committing the scale slider calls onScale", async () => {
    const onScale = vi.fn()
    render(<MoreEditor {...moreProps({ onScale })} />)
    await openMore()
    const slider = await screen.findByRole("slider")
    slider.focus()
    await userEvent.keyboard("{ArrowRight}")
    await waitFor(() => expect(onScale).toHaveBeenCalledWith(2 ** 0.05))
  })

  it("Reset restores the scale to 1", async () => {
    const onScale = vi.fn()
    render(<MoreEditor {...moreProps({ scale: 2, onScale })} />)
    await openMore()
    await userEvent.click(screen.getByRole("button", { name: "Reset" }))
    expect(onScale).toHaveBeenCalledWith(1)
  })

  it("picking a source for the Width row calls onChannel", async () => {
    const onChannel = vi.fn()
    render(<MoreEditor {...moreProps({ onChannel })} />)
    await openMore()
    await userEvent.click(screen.getByRole("button", { name: "Width" }))
    await userEvent.click(await screen.findByRole("option", { name: /s_nom/ }))
    expect(onChannel).toHaveBeenCalledWith("width", {
      kind: "attribute",
      component: "Line",
      name: "s_nom",
    })
  })
})

describe("useEncoding through the chips", () => {
  const KEY = "network:n1"

  const seen: { encoding?: ReturnType<typeof useEncoding> } = {}

  function Harness({ sources }: { sources: MapSourcesResponse }) {
    const encoding = useEncoding(sources)
    useEffect(() => {
      seen.encoding = encoding
    })
    return <EncodingChips {...encoding} sources={sources} />
  }

  // Reads the entry back from the store, as the workspace does, so a write re-renders.
  let hostSources = SOURCES

  function Host() {
    const entry = useTabStore((st) => st.projects.p1!.groups[0].entries[0])
    return (
      <TabProvider groupId="g1" entry={entry} isFocused>
        <Harness sources={hostSources} />
      </TabProvider>
    )
  }

  function renderWithTab(fields: TabEntry["state"]["fields"] = {}, sources = SOURCES) {
    hostSources = sources
    const entry: TabEntry = {
      key: KEY,
      desc: { kind: "network", path: "n1", projectId: "p1" },
      state: { fields, scratch: {} },
    }
    useTabStore.setState({
      projects: {
        p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" },
      },
      activeProjectId: "p1",
    })
    render(<Host />)
  }

  const tabState = () => useTabStore.getState().projects.p1?.groups[0].entries[0].state.fields

  it("opens Size on its default with a clean tab", () => {
    renderWithTab()
    expect(screen.getByRole("button", { name: /^Size/ }).textContent).toBe(
      "Size – Optimal capacity",
    )
  })

  it("picking None on Size stores none and shows the bare chip", async () => {
    renderWithTab()
    await userEvent.click(screen.getByRole("button", { name: /^Size/ }))
    await userEvent.click(await screen.findByRole("option", { name: "None" }))
    expect(tabState()?.size).toBe("none")
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /^Size/ }).textContent).toBe("Size"),
    )
  })

  it("marks None selected in the picker once Size is none", async () => {
    renderWithTab({ size: "none" })
    await userEvent.click(screen.getByRole("button", { name: "Size" }))
    expect(await screen.findByRole("option", { name: "None" })).toHaveAttribute(
      "aria-selected",
      "true",
    )
  })
  it("turns flow on by default when the network has flows", () => {
    renderWithTab()
    expect(screen.getByRole("button", { name: "Flow" })).toHaveAttribute("aria-pressed", "true")
    expect(seen.encoding?.resolutions.flow).toMatchObject({
      state: "active",
      ref: { kind: "statistic", name: "transmission" },
    })
  })

  it("stores 0 when flow is turned off and reads it back as off", async () => {
    renderWithTab()
    await userEvent.click(screen.getByRole("button", { name: "Flow" }))
    expect(tabState()?.flow).toBe("0")
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Flow" })).toHaveAttribute("aria-pressed", "false"),
    )
    expect(seen.encoding?.resolutions.flow).toEqual({ state: "off" })
  })

  it("shows no Flow toggle on a network without flows", () => {
    renderWithTab({}, { ...SOURCES, statistics: { ...SOURCES.statistics, branch: [] } })
    expect(screen.queryByRole("button", { name: "Flow" })).not.toBeInTheDocument()
    expect(seen.encoding?.flowAvailable).toBe(false)
    expect(seen.encoding?.resolutions.flow).toEqual({ state: "off" })
  })
})
