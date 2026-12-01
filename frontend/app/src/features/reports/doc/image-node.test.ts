import { describe, expect, it } from "vitest"
import { newReportEditor } from "./editor"
import { resolveReportImageSrc } from "./image-node"

describe("resolveReportImageSrc", () => {
  it("resolves a relative path to the workdir route", () => {
    expect(resolveReportImageSrc("figures/x.png", "p1")).toBe(
      "/api/v1/projects/p1/workdir/figures/x.png",
    )
  })

  it.each([
    "https://example.com/x.png",
    "http://example.com/x.png",
    "data:image/png;base64,AAAA",
    "/abs.png",
    "//cdn.example.com/x.png",
    "../x.png",
    "a/../../x.png",
    "#frag",
  ])("leaves %s unchanged", (src) => {
    expect(resolveReportImageSrc(src, "p1")).toBe(src)
  })

  it("leaves a relative path unchanged without a project", () => {
    expect(resolveReportImageSrc("figures/x.png", undefined)).toBe("figures/x.png")
  })
})

describe("report image rendering", () => {
  function renderedSrc(md: string): string | null {
    const editor = newReportEditor({ content: md, editable: false, projectId: "p1" })
    const src = editor.view.dom.querySelector("img")?.getAttribute("src") ?? null
    editor.destroy()
    return src
  }

  it("draws a relative image from the project workdir", () => {
    expect(renderedSrc("![caption](figures/x.png)")).toMatch(
      /\/projects\/p1\/workdir\/figures\/x\.png$/,
    )
  })

  it("keeps an absolute image URL", () => {
    expect(renderedSrc("![caption](https://example.com/x.png)")).toBe("https://example.com/x.png")
  })
})
