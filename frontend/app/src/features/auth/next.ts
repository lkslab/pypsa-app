/**
 * Keep post-login redirects on this origin. Parsed rather than pattern-matched:
 * the URL parser is what turns `/\evil.com` into a protocol-relative URL, so
 * asking it for the origin closes every spelling of that at once.
 */
export function safeNext(next: string | null): string {
  if (!next) return "/"
  try {
    const url = new URL(next, window.location.origin)
    if (url.origin !== window.location.origin) return "/"
    return url.pathname + url.search + url.hash
  } catch {
    return "/"
  }
}
