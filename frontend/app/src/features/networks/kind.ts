import { createElement, lazy, useMemo } from "react";
import { CircleAlert, Trash2, Upload } from "lucide-react";
import { PypsaIcon } from "@/components/PypsaIcon";
import { Spinner } from "@/components/ui/spinner";
import { MAP_FIELDS, MAP_SCRATCH } from "@/features/map";
import { TABLES_SCRATCH } from "@/features/tables";
import { isNotFound } from "@/lib/api/client";
import type { NetworkEntry } from "@/lib/api/client";
import {
  useNetworkDetail,
  useProjectNetwork,
  useProjectNetworks,
} from "@/lib/api/queries";
import { networkFileName, networkFolder } from "@/lib/network-path";
import { encodeUrlPath } from "@/lib/url-path";
import { showDialog } from "@/stores/dialogs";
import type { RowMenuItem, TabKind } from "@/workspace";
import { NETWORK_FIELDS } from "./fields";

export type NetworkDescriptor = {
  kind: "network";
  path: string;
  projectId: string;
};

/** Percent-decoding that leaves a malformed escape as typed rather than throwing on a hand-edited URL. */
function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch (e) {
    if (e instanceof URIError) return value;
    throw e;
  }
}

/** The folders workflows and uploads write networks to, listed first and in this order. */
const KNOWN_FOLDERS = ["results/networks", "resources/networks", "networks"];

/** Entries grouped by folder: the known folders first, any other alphabetically, each keeping listing order. */
function orderNetworks(entries: readonly NetworkEntry[]): NetworkEntry[] {
  const rank = (folder: string) => {
    const i = KNOWN_FOLDERS.indexOf(folder);
    return i === -1 ? KNOWN_FOLDERS.length : i;
  };
  return [...entries].sort((a, b) => {
    const fa = networkFolder(a.path);
    const fb = networkFolder(b.path);
    return rank(fa) - rank(fb) || (fa < fb ? -1 : fa > fb ? 1 : 0);
  });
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
    const path = safeDecode(raw);
    return path ? { kind: "network", path, projectId } : null;
  },
  fields: NETWORK_FIELDS,
  sections: [
    {
      id: "map",
      label: "Map",
      fields: MAP_FIELDS,
      scratch: MAP_SCRATCH,
      component: lazy(() =>
        import("./sections").then((m) => ({ default: m.MapSection })),
      ),
    },
    {
      id: "tables",
      label: "Tables",
      fields: [],
      scratch: TABLES_SCRATCH,
      component: lazy(() =>
        import("./sections").then((m) => ({ default: m.TablesSection })),
      ),
    },
  ],
  defaultSection: () => "map",
  content: lazy(() => import("./NetworkTab")),
  Icon: PypsaIcon,
  // The path names the tab until the listing says better, so a restored tab never flashes a placeholder.
  useName: (desc) =>
    useProjectNetwork(desc.projectId, desc.path)?.name ||
    networkFileName(desc.path),
  useOwner: (desc) => {
    const { data, error } = useNetworkDetail(desc.projectId, desc.path);
    return {
      projectId: data ? desc.projectId : undefined,
      missing: isNotFound(error),
    };
  },
  references: true,
  explorer: {
    label: "Networks",
    order: 1,
    useList: (projectId) => {
      const { data, isError } = useProjectNetworks(projectId);
      const entries = data?.data;
      const items = useMemo(() => entries && orderNetworks(entries), [entries]);
      return { items, isError };
    },
    rowOf: (n, projectId) => ({
      desc: { kind: "network", path: n.path, projectId },
      label: n.name,
      group: networkFolder(n.path),
      icon:
        n.state === "converting"
          ? createElement(Spinner, { delay: 0, className: "size-3.5" })
          : n.state === "failed"
            ? createElement(CircleAlert, {
                className: "size-3.5 shrink-0 text-destructive",
              })
            : createElement(PypsaIcon, {
                className: "size-3.5 shrink-0 text-muted-foreground",
              }),
      status:
        n.state === "converting"
          ? "active"
          : n.state === "failed"
            ? "failed"
            : undefined,
      title:
        n.state === "failed"
          ? (n.error ?? n.path)
          : n.state === "converting"
            ? n.path
            : undefined,
      note:
        n.state === "converting"
          ? "Converting…"
          : n.state === "failed"
            ? (n.error ?? "Conversion failed")
            : undefined,
      links: n.run_id ? [{ kind: "run", id: n.run_id }] : [],
    }),
    actions: (n, ctx): RowMenuItem[] =>
      ctx.canEdit && n.origin === "upload"
        ? [
            {
              label: "Delete",
              icon: Trash2,
              destructive: true,
              onSelect: () =>
                showDialog({
                  kind: "deleteNetwork",
                  projectId: ctx.projectId,
                  path: n.path,
                  label: n.name,
                }),
            },
          ]
        : [],
    categoryActions: (ctx): RowMenuItem[] =>
      ctx.canEdit
        ? [
            {
              label: "Upload network",
              icon: Upload,
              onSelect: () =>
                showDialog({ kind: "uploadNetwork", projectId: ctx.projectId }),
            },
          ]
        : [],
  },
} as const satisfies TabKind<
  NetworkDescriptor,
  NetworkDescriptor,
  NetworkEntry
>;
