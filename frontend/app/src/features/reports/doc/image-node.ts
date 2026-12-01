/**
 * The report image node: a relative `src` such as `figures/x.png` names a file in the
 * report's project workdir and renders from the workdir route, which serves raster
 * images inline. Only the DOM gets the resolved URL, the node's `src` attr (and so the
 * markdown) keeps the path as written. A path the resolver will not touch, `..`, a
 * leading slash, a scheme, stays raw and finds nothing; the server's path containment
 * is the real guard either way.
 */
import { Image, type ImageOptions } from "@tiptap/extension-image"
import { mergeAttributes } from "@tiptap/core"
import { workdirDownloadHref } from "@/lib/api/workdir-download"

const SCHEME = /^[a-z][a-z0-9+.-]*:/i

export function resolveReportImageSrc(src: string, projectId: string | undefined): string {
  if (!projectId || !src) return src
  if (SCHEME.test(src) || /^[/#?]/.test(src)) return src
  if (src.split("/").includes("..")) return src
  return workdirDownloadHref(projectId, src)
}

export const ReportImage = Image.extend<ImageOptions & { projectId?: string }>({
  addOptions() {
    return { ...(this.parent?.() as ImageOptions), projectId: undefined }
  },
  renderHTML({ HTMLAttributes }) {
    const attrs = mergeAttributes(this.options.HTMLAttributes, HTMLAttributes)
    if (typeof attrs.src === "string") {
      attrs.src = resolveReportImageSrc(attrs.src, this.options.projectId)
    }
    return ["img", attrs]
  },
})
