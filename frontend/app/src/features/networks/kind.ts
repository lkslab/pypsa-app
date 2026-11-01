import { lazy } from "react"
import { PypsaIcon } from "@/components/PypsaIcon"
import { MAP_FIELDS } from "@/features/map"
import { useProjectNetwork } from "@/lib/api/queries"
import { networkFileName } from "@/lib/network-path"
import { encodeUrlPath } from "@/lib/url-path"
import type { TabKind } from "@/workspace"

/** The network tab's entity: the project and the record path inside it. */
export interface NetworkRef {
  projectId: string
  path: string
}

export type NetworkDescriptor = { kind: "network"; path: string }

/** Percent-decoding that leaves a malformed escape as typed rather than throwing on a hand-edited URL. */
function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value)
  } catch (e) {
    if (e instanceof URIError) return value
    throw e
  }
}

export const NETWORK_KIND = {
  id: "network",
  segment: "networks",
  isDescriptor: (v): v is NetworkDescriptor =>
    !!v &&
    typeof v === "object" &&
    (v as { kind?: unknown }).kind === "network" &&
    typeof (v as { path?: unknown }).path === "string",
  key: (desc) => desc.path,
  encodeId: (desc) => encodeUrlPath(desc.path),
  decodeId: (raw) => {
    const path = safeDecode(raw)
    return path ? { kind: "network", path } : null
  },
  fields: [
    { name: "component", default: "", history: "replace" },
    { name: "row", default: "", history: "replace" },
    { name: "section", default: "map", history: "replace" },
  ],
  sections: [
    {
      id: "map",
      label: "Map",
      fields: MAP_FIELDS,
      component: lazy(() => import("./sections").then((m) => ({ default: m.MapSection }))),
    },
    {
      id: "tables",
      label: "Tables",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.TablesSection }))),
    },
  ],
  defaultSection: () => "map",
  content: lazy(() => import("./NetworkTab")),
  Icon: PypsaIcon,
  // The path names the tab until the listing says better, so a restored tab never flashes a placeholder.
  useName: (desc, projectId) => useProjectNetwork(projectId, desc.path)?.name || networkFileName(desc.path),
  pins: true,
  references: true,
} as const satisfies TabKind<NetworkDescriptor, NetworkRef>
