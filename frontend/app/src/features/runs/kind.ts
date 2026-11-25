import { createElement, lazy } from "react"
import { Ban, Play, Trash2 } from "lucide-react"
import { DateTime } from "@/components/date-time"
import { RunStatusDot } from "@/components/run-status"
import type { RunListResponse, RunResponse } from "@/lib/api/types"
import { isTerminalRun, useProjectRuns, useRun } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { runLabel } from "@/lib/run-label"
import { showDialog } from "@/stores/dialogs"
import type { RowMenuItem, TabKind } from "@/workspace"
import { JOB_FIELDS, RUN_FIELDS } from "./fields"
import { RunStatusGlyph } from "./RunStatusGlyph"
import { CONFIG_SCRATCH, JOBS_SCRATCH, EXECUTION_SCRATCH } from "./scratch"

type RunListItem = RunListResponse["data"][number]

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
  fields: RUN_FIELDS,
  sections: [
    {
      id: "overview",
      label: "Overview",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.OverviewSection }))),
    },
    {
      id: "inputs",
      label: "Inputs",
      unseenLabel: "New inputs",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.InputsSection }))),
    },
    {
      id: "compare",
      label: "Compare",
      unseenLabel: "New comparisons",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.CompareSection }))),
    },
    {
      id: "jobs",
      label: "Jobs",
      fields: JOB_FIELDS,
      scratch: JOBS_SCRATCH,
      component: lazy(() => import("./sections").then((m) => ({ default: m.JobsSection }))),
    },
    {
      id: "execution",
      label: "Execution",
      fields: [],
      scratch: EXECUTION_SCRATCH,
      component: lazy(() => import("./sections").then((m) => ({ default: m.ExecutionSection }))),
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
      scratch: CONFIG_SCRATCH,
      component: lazy(() => import("./sections").then((m) => ({ default: m.ConfigSection }))),
    },
  ],
  defaultSection: (run) => (isTerminalRun(run.status) ? "overview" : "execution"),
  content: lazy(() => import("./RunPage")),
  Watch: lazy(() => import("./BoardWatch")),
  Icon: Play,
  useName: (desc) => {
    const { data: run } = useRun(desc.runId, { throwOnError: false })
    return run && runLabel(run.configfile, run.workflow)
  },
  useOwner: (desc) => {
    // A server with runs off has nothing to answer with, so the pane shows its own notice.
    const { runsEnabled } = useAuth()
    const { data } = useRun(runsEnabled ? desc.runId : undefined)
    return { projectId: data?.project_id }
  },
  Glyph: RunStatusGlyph,
  references: true,
  explorer: {
    label: "Runs",
    order: 2,
    empty: "The assistant starts runs.",
    useList: (projectId) => {
      const { runsEnabled } = useAuth()
      const { data } = useProjectRuns(projectId, { enabled: runsEnabled })
      return { items: data?.data, unavailable: !runsEnabled }
    },
    rowOf: (r, projectId) => ({
      desc: { kind: "run", runId: r.id, projectId },
      label: runLabel(r.configfile, r.workflow),
      icon: createElement(RunStatusDot, { status: r.status, cancelling: r.cancelling }),
      status: !isTerminalRun(r.status)
        ? "active"
        : r.status === "FAILED" || r.status === "CRASHED"
          ? "failed"
          : undefined,
      trailing: createElement(
        "span",
        { className: "text-2xs text-muted-foreground" },
        createElement(DateTime, { value: r.created_at }),
      ),
      links: [],
    }),
    actions: (r, ctx): RowMenuItem[] => {
      if (!ctx.canEdit) return []
      const label = runLabel(r.configfile, r.workflow)
      return [
        ...(isTerminalRun(r.status)
          ? []
          : [
              {
                label: "Cancel run",
                icon: Ban,
                onSelect: () => showDialog({ kind: "cancel-run", id: r.id, label }),
              },
            ]),
        {
          label: "Delete",
          icon: Trash2,
          destructive: true,
          onSelect: () => showDialog({ kind: "delete-run", id: r.id, label }),
        },
      ]
    },
    categoryActions: () => [],
  },
} as const satisfies TabKind<RunDescriptor, RunResponse, RunListItem>
