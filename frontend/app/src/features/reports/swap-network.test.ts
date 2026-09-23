import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./doc/editor"
import { plotNetworks, swapPlotNetwork } from "./swap-network"

function edit(md: string) {
  return newReportEditor({ content: md, editable: true })
}

describe("plotNetworks", () => {
  it("lists distinct network ids in document order", () => {
    const editor = edit(
      [
        '::plot{kind="capacity" network="base"}',
        "",
        '::plot{kind="energy" network="scenario-a"}',
        "",
        '::plot{kind="energy" network="base"}',
      ].join("\n"),
    )
    expect(plotNetworks(editor)).toEqual(["base", "scenario-a"])
    editor.destroy()
  })

  it("finds plot nodes nested inside a row", () => {
    const md =
      ':::row\n\n::plot{kind="capacity" network="base"}\n\n::plot{kind="energy" network="scenario-a"}\n\n:::'
    const editor = edit(md)
    expect(plotNetworks(editor)).toEqual(["base", "scenario-a"])
    editor.destroy()
  })

  it("returns an empty list when the document holds no plot directive", () => {
    const editor = edit("Just prose, nothing to plot.")
    expect(plotNetworks(editor)).toEqual([])
    editor.destroy()
  })

  it("ignores figure directives, which carry no network attr", () => {
    const editor = edit('::figure{id="fig-1"}')
    expect(plotNetworks(editor)).toEqual([])
    editor.destroy()
  })
})

describe("swapPlotNetwork", () => {
  it("rewrites every matching node and leaves other networks and figure nodes alone", () => {
    const md = [
      '::plot{kind="capacity" network="base"}',
      "",
      '::plot{kind="energy" network="scenario-a"}',
      "",
      '::figure{id="fig-1"}',
    ].join("\n")
    const editor = edit(md)
    const count = swapPlotNetwork(editor, "base", "scenario-b")
    expect(count).toBe(1)

    const out = editorMarkdown(editor)
    expect(out).toContain('network="scenario-b"')
    expect(out).toContain('network="scenario-a"')
    expect(out).not.toContain('network="base"')
    expect(out).toContain('::figure{id="fig-1"}')
    editor.destroy()
  })

  it("rewrites every plot node sharing the source network, in one go", () => {
    const md = ['::plot{kind="capacity" network="base"}', "", '::plot{kind="energy" network="base"}'].join(
      "\n",
    )
    const editor = edit(md)
    const count = swapPlotNetwork(editor, "base", "scenario-b")
    expect(count).toBe(2)

    const out = editorMarkdown(editor)
    expect(out.match(/network="scenario-b"/g)).toHaveLength(2)
    editor.destroy()
  })

  it("returns 0 and leaves the document untouched when nothing matches", () => {
    const md = '::plot{kind="capacity" network="base"}'
    const editor = edit(md)
    const count = swapPlotNetwork(editor, "nope", "scenario-b")
    expect(count).toBe(0)
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("undo restores the old markdown in one step", () => {
    const md = '::plot{kind="capacity" network="base"}'
    const editor = edit(md)
    swapPlotNetwork(editor, "base", "scenario-b")
    expect(editorMarkdown(editor)).toContain('network="scenario-b"')

    editor.commands.undo()
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("swaps a plot node nested inside a row", () => {
    const md = ':::row\n\n::plot{kind="capacity" network="base"}\n\n::plot{kind="energy" network="base"}\n\n:::'
    const editor = edit(md)
    const count = swapPlotNetwork(editor, "base", "scenario-b")
    expect(count).toBe(2)
    expect(editorMarkdown(editor)).not.toContain('network="base"')
    editor.destroy()
  })
})
