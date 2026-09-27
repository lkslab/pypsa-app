/**
 * A basename's stem: its final extension, if any, stripped, mirroring the
 * backend's own `path.stem` naming for a single-file registration. Shared by
 * every dialog that names a project after a picked file or URL. `undefined`
 * only for an empty basename — a leading-dot name (e.g. `.gitignore`) has no
 * extension by this rule and is kept whole.
 */
export function stemOf(basename: string): string | undefined {
  if (!basename) return undefined
  const dot = basename.lastIndexOf(".")
  return dot > 0 ? basename.slice(0, dot) : basename
}
