/**
 * Percent-encode a path's segments individually, keeping the slashes between
 * them literal. Every place a workdir- or run-output-relative path (which can
 * itself contain slashes, for a nested file) becomes part of a URL needs this
 * instead of a plain `encodeURIComponent`, which would also escape those
 * slashes into `%2F`, a form the server-side route does not expect.
 */
export const encodeUrlPath = (path: string): string =>
  path.split("/").map(encodeURIComponent).join("/")
