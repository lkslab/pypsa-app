/** Helpers over a network's project-relative record path, its whole identity. */

const RECORD_SUFFIX = /\.record$/

/** The record's file name without its `.record` suffix, the row label when no display name is at hand. */
export const networkFileName = (path: string): string => {
  const name = path.slice(path.lastIndexOf("/") + 1)
  return name.replace(RECORD_SUFFIX, "") || name
}

/** The folder holding a record, "" for the project root. */
export const networkFolder = (path: string): string => {
  const idx = path.lastIndexOf("/")
  return idx === -1 ? "" : path.slice(0, idx)
}

/** A usable record path: non-empty, relative, and never climbing out of the project. */
export const isNetworkPath = (path: string): boolean =>
  path !== "" && !path.startsWith("/") && !path.split("/").includes("..")
