/**
 * A basename's stem: its final extension, if any, stripped, mirroring the
 * backend's own `path.stem` naming for a single-file registration. Shared by
 * every dialog that names a project after a picked file or URL. `undefined`
 * when nothing survives (an empty basename, or one that is itself just a
 * leading dot).
 */
export function stemOf(basename: string): string | undefined {
  if (!basename) return undefined
  const dot = basename.lastIndexOf(".")
  const stem = dot > 0 ? basename.slice(0, dot) : basename
  return stem || undefined
}
