import { lazy } from "react"
import { FileText } from "lucide-react"
import { isNotFound } from "@/lib/api/client"
import { useReport } from "@/lib/api/queries"
import type { TabKind } from "@/workspace"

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
  useName: (desc) => useReport(desc.reportId).data?.name,
  useOwner: (desc) => {
    const { data, error } = useReport(desc.reportId)
    return { projectId: data?.project_id, missing: isNotFound(error) }
  },
  pins: true,
  references: true,
} as const satisfies TabKind<ReportDescriptor, string>
