/** Workdir downloads that read the door's answer before the browser takes over. */
import { encodeUrlPath } from "@/lib/url-path"
import { redirectOnUnauthorized } from "./client"

/** The door's error body, typed here because the OpenAPI schema omits it. */
export interface DoorErrorBody {
  detail: string
  /** Branch on this, not on `code`, which only a fill sets. */
  state: string
  /** The file the answer is about, on a chart render's refusal. */
  path?: string | null
  size?: number | null
  source?: string | null
  run_id?: string | null
  bytes_done?: number | null
  bytes_total?: number | null
  code?: string | null
}

export type DownloadCheck = { ok: true } | { ok: false; status: number; body: DoorErrorBody }

export const workdirDownloadHref = (projectId: string, path: string) =>
  `/api/v1/projects/${projectId}/workdir/${encodeUrlPath(path)}`

/** Ask the door for `path`, aborting a 2xx before its body so nothing loads into memory. */
export async function checkWorkdirDownload(
  projectId: string,
  path: string,
): Promise<DownloadCheck> {
  const controller = new AbortController()
  const href = workdirDownloadHref(projectId, path)
  const response = await fetch(href, {
    credentials: "include",
    signal: controller.signal,
  })
  if (response.ok) {
    controller.abort()
    return { ok: true }
  }
  redirectOnUnauthorized(response, href)
  const body = (await response.json()) as DoorErrorBody
  return { ok: false, status: response.status, body }
}

/** Hand `href` to the browser's own download, as a plain download link would. */
export function startBrowserDownload(href: string) {
  const link = document.createElement("a")
  link.href = href
  link.download = ""
  document.body.appendChild(link)
  link.click()
  link.remove()
}
