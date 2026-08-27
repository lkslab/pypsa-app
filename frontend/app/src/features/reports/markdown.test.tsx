/**
 * The prose renderer. Two things matter: that the subset renders, and that
 * everything outside it stays text — a report is authored content, so anything
 * that could become markup would be a stored XSS.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { renderMarkdown } from "./markdown"

const view = (source: string) => render(<div data-testid="out">{renderMarkdown(source)}</div>)
const out = () => screen.getByTestId("out")

describe("renderMarkdown", () => {
  it.each([
    ["plain prose", "The coal exit.", "The coal exit."],
    ["a single newline, kept as written", "One line\nnext line", "One line\nnext line"],
    ["a stray asterisk", "2 * 3 = 6", "2 * 3 = 6"],
    ["an unclosed mark", "**not bold", "**not bold"],
    ["a bare bracket", "see [1] below", "see [1] below"],
  ])("leaves %s alone", (_name, source, expected) => {
    view(source)
    expect(out().textContent).toBe(expected)
  })

  it("splits paragraphs on a blank line", () => {
    view("First.\n\nSecond.")
    const paragraphs = out().querySelectorAll("p")
    expect(Array.from(paragraphs, (p) => p.textContent)).toEqual(["First.", "Second."])
  })

  it.each([
    ["bold", "a **coal** exit", "strong", "coal"],
    ["italic", "a *coal* exit", "em", "coal"],
    ["code", "read `net.buses` first", "code", "net.buses"],
  ])("renders %s", (_name, source, tag, marked) => {
    view(source)
    expect(out().querySelector(tag)?.textContent).toBe(marked)
  })

  it("renders a bullet list with markers", () => {
    view("- coal out\n- wind in")
    const list = out().querySelector("ul")
    expect(list?.className).toContain("list-disc")
    expect(Array.from(list?.querySelectorAll("li") ?? [], (li) => li.textContent)).toEqual([
      "coal out",
      "wind in",
    ])
  })

  it("keeps prose and bullets in the order they were written", () => {
    view("Findings:\n- coal out\nand that is all")
    expect(Array.from(out().children, (el) => el.tagName)).toEqual(["P", "UL", "P"])
  })

  it("renders an http link that cannot reach back into this tab", () => {
    view("see [the docs](https://pypsa.org/docs)")
    const link = out().querySelector("a")
    expect(link).toHaveAttribute("href", "https://pypsa.org/docs")
    expect(link).toHaveAttribute("target", "_blank")
    expect(link).toHaveAttribute("rel", "noopener noreferrer")
    expect(link?.textContent).toBe("the docs")
  })

  describe("refuses to produce markup", () => {
    it.each([
      ["a javascript: url", "[click](javascript:alert(1))"],
      ["a data: url", "[click](data:text/html,<script>alert(1)</script>)"],
      ["a relative url", "[click](/networks/1)"],
    ])("renders %s as the text that was typed", (_name, source) => {
      view(source)
      expect(out().querySelector("a")).toBeNull()
      expect(out().textContent).toBe(source)
    })

    it.each([
      ["a script tag", "<script>alert(1)</script>"],
      ["an image handler", '<img src=x onerror="alert(1)">'],
      ["an iframe", "<iframe src=https://evil.test></iframe>"],
    ])("renders %s literally", (_name, source) => {
      view(source)
      expect(out().querySelector("script")).toBeNull()
      expect(out().querySelector("img")).toBeNull()
      expect(out().querySelector("iframe")).toBeNull()
      expect(out().textContent).toBe(source)
    })

    it("does not let a mark smuggle a tag through", () => {
      view("**<script>alert(1)</script>**")
      expect(out().querySelector("script")).toBeNull()
      expect(out().querySelector("strong")?.textContent).toBe("<script>alert(1)</script>")
    })
  })

  it("renders headings", () => {
    render(<div>{renderMarkdown("## Findings\ntext")}</div>)
    expect(screen.getByText("Findings").tagName).toMatch(/H[34]/)
  })

  it("renders fenced code blocks verbatim", () => {
    render(<div>{renderMarkdown("```\nconst a = 1\n**not bold**\n```")}</div>)
    const pre = screen.getByText(/const a = 1/)
    expect(pre.closest("pre")).not.toBeNull()
    expect(screen.getByText(/\*\*not bold\*\*/)).toBeTruthy()
  })
})
