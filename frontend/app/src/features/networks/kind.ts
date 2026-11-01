import { lazy } from "react"
import { PypsaIcon } from "@/components/PypsaIcon"
import { MAP_FIELDS } from "@/features/map"
import { isNotFound } from "@/lib/api/client"
import { useNetworkDetail, useProjectNetwork } from "@/lib/api/queries"
import { networkFileName } from "@/lib/network-path"
import { encodeUrlPath } from "@/lib/url-path"
import type { TabKind } from "@/workspace"

export type NetworkDescriptor = { kind: "network"; path: string; projectId: string }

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
    typeof (v as { path?: unknown }).path === "string" &&
    typeof (v as { projectId?: unknown }).projectId === "string",
  key: (desc) => desc.path,
  encodeId: (desc) => encodeUrlPath(desc.path),
  decodeId: (raw, projectId) => {
    const path = safeDecode(raw)
    return path ? { kind: "network", path, projectId } : null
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
  useName: (desc) => useProjectNetwork(desc.projectId, desc.path)?.name || networkFileName(desc.path),
  useOwner: (desc) => {
    const { data, error } = useNetworkDetail(desc.projectId, desc.path)
    return { projectId: data ? desc.projectId : undefined, missing: isNotFound(error) }
  },
  pins: true,
  references: true,
} as const satisfies TabKind<NetworkDescriptor, NetworkDescriptor>
