/**
 * GitHub issue-link builder: turns an in-app bug/idea/other report into a
 * prefilled `github.com/.../issues/new` URL. Falls back to the bare template
 * link (no query string) once the encoded URL would be too long for a
 * browser location bar, so the caller copies `body` to the clipboard instead
 * and opens the fallback link to paste it in.
 */

export const GITHUB_REPO = "lkslab/pypsa-app"
export const GITHUB_ISSUES_URL = `https://github.com/${GITHUB_REPO}/issues`
export const ISSUE_URL_MAX = 8000

const TITLE_MAX = 80

export interface IssueContext {
  route: string
  appVersion: string
  /** Free text for the report; "unknown" until /version has loaded. */
  mode: string
  userAgent: string
  sessionId?: string | null
}

export type ReportKind = "bug" | "idea" | "other"

function titleFrom(text: string): string {
  const firstLine = text.split("\n")[0] ?? ""
  return firstLine.slice(0, TITLE_MAX)
}

function contextBlock(ctx: IssueContext): string {
  return [
    "---",
    `Version: ${ctx.appVersion}`,
    `Mode: ${ctx.mode}`,
    `Route: ${ctx.route}`,
    `User agent: ${ctx.userAgent}`,
    `Session: ${ctx.sessionId ?? "none"}`,
  ].join("\n")
}

function query(params: Record<string, string>): string {
  return Object.entries(params)
    .map(([key, value]) => `${key}=${encodeURIComponent(value)}`)
    .join("&")
}

/**
 * Builds a prefilled GitHub issue link for a report. `body` is always the
 * full text plus a trailing context block, ready for the clipboard as a
 * fallback for when `tooLong` sends the caller to a bare template link.
 */
export function buildIssueLink(
  kind: ReportKind,
  text: string,
  ctx: IssueContext,
): { url: string; tooLong: boolean; body: string } {
  const body = `${text}\n\n${contextBlock(ctx)}`

  const url =
    kind === "bug"
      ? `${GITHUB_ISSUES_URL}/new?${query({
          template: "bug.yml",
          title: titleFrom(text),
          description: text,
          version: ctx.appVersion,
          mode: ctx.mode,
          route: ctx.route,
        })}`
      : `${GITHUB_ISSUES_URL}/new?${query({
          title: "",
          labels: kind,
          body,
        })}`

  const tooLong = url.length > ISSUE_URL_MAX
  const fallbackUrl =
    kind === "bug" ? `${GITHUB_ISSUES_URL}/new?template=bug.yml` : `${GITHUB_ISSUES_URL}/new`

  return { url: tooLong ? fallbackUrl : url, tooLong, body }
}
