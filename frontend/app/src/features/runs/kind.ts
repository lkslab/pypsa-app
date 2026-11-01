import { lazy } from "react"
import { Play } from "lucide-react"
import { isNotFound, type RunResponse } from "@/lib/api/client"
import { isTerminalRun, useRun } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { runLabel } from "@/lib/run-label"
import type { TabKind } from "@/workspace"
import { RunStatusGlyph } from "./RunStatusGlyph"

export type RunDescriptor = { kind: "run"; runId: string; projectId: string }

export const RUN_KIND = {
  id: "run",
  segment: "runs",
  isDescriptor: (v): v is RunDescriptor =>
    !!v &&
    typeof v === "object" &&
    (v as { kind?: unknown }).kind === "run" &&
    typeof (v as { runId?: unknown }).runId === "string" &&
    typeof (v as { projectId?: unknown }).projectId === "string",
  key: (desc) => desc.runId,
  encodeId: (desc) => desc.runId,
  decodeId: (raw, projectId) => {
    const id = raw.endsWith("/") ? raw.slice(0, -1) : raw
    return id && !id.includes("/") ? { kind: "run", runId: id, projectId } : null
  },
  fields: [{ name: "section", default: "", history: "replace" }],
  sections: [
    {
      id: "overview",
      label: "Overview",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.OverviewSection }))),
    },
    {
      id: "jobs",
      label: "Jobs",
      fields: [{ name: "job", default: "", history: "replace" }],
      component: lazy(() => import("./sections").then((m) => ({ default: m.JobsSection }))),
    },
    {
      id: "logs",
      label: "Logs",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.LogsSection }))),
    },
    {
      id: "outputs",
      label: "Outputs",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.OutputsSection }))),
    },
    {
      id: "config",
      label: "Config",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.ConfigSection }))),
    },
  ],
  defaultSection: (run) => (isTerminalRun(run.status) ? "overview" : "logs"),
  content: lazy(() => import("./RunPage")),
  Icon: Play,
  useName: (desc) => {
    const { data: run } = useRun(desc.runId)
    return run && runLabel(run.configfile, run.workflow)
  },
  useOwner: (desc) => {
    // A server with runs off has nothing to answer with, so the pane shows its own notice.
    const { runsEnabled } = useAuth()
    const { data, error } = useRun(runsEnabled ? desc.runId : undefined)
    return { projectId: data?.project_id, missing: isNotFound(error) }
  },
  Glyph: RunStatusGlyph,
  pins: true,
  references: true,
} as const satisfies TabKind<RunDescriptor, RunResponse>
