import { createElement, lazy } from "react"
import { FileText, Plus, Trash2 } from "lucide-react"
import type { ProjectContentsResponse } from "@/lib/api/types"
import { createProjectReport, useProjectContents, useReport } from "@/lib/api/queries"
import { showDialog } from "@/stores/dialogs"
import type { RowMenuItem, TabKind } from "@/workspace"

type ReportRef = ProjectContentsResponse["reports"][number]

export type ReportDescriptor = { kind: "report"; reportId: string; projectId: string }

export const REPORT_KIND = {
  id: "report",
  segment: "reports",
  isDescriptor: (v): v is ReportDescriptor =>
    !!v &&
    typeof v === "object" &&
    (v as { kind?: unknown }).kind === "report" &&
    typeof (v as { reportId?: unknown }).reportId === "string" &&
    typeof (v as { projectId?: unknown }).projectId === "string",
  key: (desc) => desc.reportId,
  encodeId: (desc) => desc.reportId,
  decodeId: (raw, projectId) => {
    const id = raw.endsWith("/") ? raw.slice(0, -1) : raw
    return id && !id.includes("/") ? { kind: "report", reportId: id, projectId } : null
  },
  fields: [],
  sections: [
    {
      id: "document",
      label: "Document",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.DocumentSection }))),
    },
  ],
  defaultSection: () => "document",
  content: lazy(() => import("./ReportTab")),
  Icon: FileText,
  useName: (desc) => useReport(desc.reportId, { throwOnError: false }).data?.name,
  useOwner: (desc) => {
    const { data } = useReport(desc.reportId)
    return { projectId: data?.project_id }
  },
  references: true,
  explorer: {
    label: "Reports",
    order: 0,
    useList: (projectId) => {
      const { data } = useProjectContents(projectId)
      return { items: data?.reports }
    },
    rowOf: (r, projectId) => ({
      desc: { kind: "report", reportId: r.id, projectId },
      label: r.name,
      icon: createElement(FileText, { className: "size-3.5 shrink-0 text-muted-foreground" }),
      links: r.network_paths.map((path) => ({ kind: "network" as const, id: path })),
      trailing:
        r.network_paths.length > 0
          ? createElement(
              "span",
              {
                "aria-label": `${r.network_paths.length} networks`,
                className: "text-2xs text-muted-foreground",
              },
              r.network_paths.length,
            )
          : undefined,
    }),
    actions: (r, ctx): RowMenuItem[] =>
      ctx.canEdit
        ? [
            {
              label: "Delete",
              icon: Trash2,
              destructive: true,
              onSelect: () => showDialog({ kind: "delete-report", id: r.id, label: r.name }),
            },
          ]
        : [],
    categoryActions: (ctx): RowMenuItem[] =>
      ctx.canEdit
        ? [
            {
              label: "Create report",
              icon: Plus,
              onSelect: () => {
                void createProjectReport(ctx.queryClient, ctx.projectId).then((report) => {
                  if (report)
                    ctx.open({ kind: "report", reportId: report.id, projectId: ctx.projectId })
                })
              },
            },
          ]
        : [],
  },
} as const satisfies TabKind<ReportDescriptor, string, ReportRef>
