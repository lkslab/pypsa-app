import { describe, expect, it } from "vitest"
import { buildIssueLink, GITHUB_ISSUES_URL, ISSUE_URL_MAX } from "./links"
import type { IssueContext } from "./links"

const ctx: IssueContext = {
  route: "/projects/abc",
  appVersion: "2026.9.0",
  mode: "server",
  userAgent: "vitest-agent",
  sessionId: "session-123",
}

describe("buildIssueLink", () => {
  it("bug: targets the bug template and carries the four field ids URL-encoded", () => {
    const { url, tooLong } = buildIssueLink("bug", "Crashes when I do a thing", ctx)

    expect(tooLong).toBe(false)
    expect(url.startsWith(`${GITHUB_ISSUES_URL}/new?`)).toBe(true)
    expect(url).toContain("template=bug.yml")
    expect(url).toContain(`description=${encodeURIComponent("Crashes when I do a thing")}`)
    expect(url).toContain(`version=${encodeURIComponent(ctx.appVersion)}`)
    expect(url).toContain(`mode=${encodeURIComponent(ctx.mode)}`)
    expect(url).toContain(`route=${encodeURIComponent(ctx.route)}`)
  })

  it("idea: carries labels=idea and the context block in body", () => {
    const { url, body } = buildIssueLink("idea", "Add a dark theme toggle", ctx)

    expect(url).toContain("labels=idea")
    expect(body).toContain("Add a dark theme toggle")
    expect(body).toContain(ctx.appVersion)
    expect(body).toContain(ctx.mode)
    expect(body).toContain(ctx.route)
    expect(body).toContain(ctx.userAgent)
    expect(body).toContain(ctx.sessionId as string)
  })

  it("sets tooLong and falls back to the bare template URL when the encoded text crosses ISSUE_URL_MAX", () => {
    const huge = "x".repeat(ISSUE_URL_MAX + 1000)

    const bug = buildIssueLink("bug", huge, ctx)
    expect(bug.tooLong).toBe(true)
    expect(bug.url).toBe(`${GITHUB_ISSUES_URL}/new?template=bug.yml`)
    expect(bug.body).toContain(huge)

    const idea = buildIssueLink("idea", huge, ctx)
    expect(idea.tooLong).toBe(true)
    expect(idea.url).toBe(`${GITHUB_ISSUES_URL}/new`)
    expect(idea.body).toContain(huge)
  })

  it("caps the title at the first line, 80 characters", () => {
    const longLine = "a".repeat(120)
    const text = `${longLine}\nsecond line ignored`

    const { url } = buildIssueLink("bug", text, ctx)

    const titleParam = new URLSearchParams(url.split("?")[1]).get("title")
    expect(titleParam).toBe(longLine.slice(0, 80))
    expect(titleParam?.length).toBe(80)
  })
})
